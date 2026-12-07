"""Chunk original text at model-token boundaries."""
from functools import cached_property
from typing import Literal

from transformers import AutoTokenizer
from vast_rag.types import DocumentChunk, ParsedDocument


class SemanticChunker:
    def __init__(
        self,
        chunk_size: int = 500,
        chunk_overlap: int = 50,
        model_name: str = "BAAI/bge-base-en-v1.5",
    ):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.model_name = model_name

    @cached_property
    def tokenizer(self):
        return AutoTokenizer.from_pretrained(self.model_name, use_fast=True)

    def chunk_document(
        self, document: ParsedDocument, category: Literal["vast-data", "general-tech"],
    ) -> list[DocumentChunk]:
        pages = document.metadata.get("page_texts") if document.format == "pdf" else None
        chunks = []
        for page, text in enumerate(pages if pages is not None else [document.text], 1):
            for window in self._windows(text):
                section = next((h for h in document.sections if h in window), None)
                chunks.append(DocumentChunk(window, {
                    "source_file": document.source_path.name,
                    "category": category,
                    "page_number": page if pages is not None else None,
                    "section": section,
                }, len(chunks)))
        return chunks

    def _windows(self, text: str):
        if not text.strip():
            return
        tokenizer = self.tokenizer
        budget = min(self.chunk_size, tokenizer.model_max_length, 512)
        capacity = budget - tokenizer.num_special_tokens_to_add(pair=False)
        offsets = tokenizer(text, add_special_tokens=False, return_offsets_mapping=True,
                            verbose=False)["offset_mapping"]
        if not offsets:
            return
        start = 0
        while start < len(offsets):
            end = min(start + capacity, len(offsets))
            left = 0 if start == 0 else offsets[start][0]
            while end > start:
                right = len(text) if end == len(offsets) else offsets[end - 1][1]
                window = text[left:right].strip()
                if len(tokenizer.encode(window, add_special_tokens=True)) <= budget:
                    break
                end -= 1
            if end == start:
                raise ValueError("Could not fit a token window within the embedding budget")
            if window:
                yield window
            if end == len(offsets):
                break
            start = end - min(self.chunk_overlap, end - start - 1)
