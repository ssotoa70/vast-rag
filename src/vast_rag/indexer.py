"""Index corpus files and publish complete document revisions."""
import hashlib
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from typing import Literal

from vast_rag.config import Config
from vast_rag.core.chunker import SemanticChunker
from vast_rag.core.embeddings import EmbeddingService
from vast_rag.core.hash_index import FileHashIndex
from vast_rag.core.published_index import PublishedIndex
from vast_rag.core.watcher import FileWatcher
from vast_rag.parsers.factory import ParserFactory

logger = logging.getLogger(__name__)
BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class DocumentIndexer:
    def __init__(self, config: Config, *, hybrid: bool = True):
        self.config = config
        self.parser_factory = ParserFactory()
        self.chunker = SemanticChunker(config.chunk_size, config.chunk_overlap, config.embedding_model)
        signature = json.dumps([2, config.embedding_model, config.chunk_size, config.chunk_overlap])
        self.vector_store = PublishedIndex(config.data_path / "v2", signature, hybrid=hybrid)
        self.hash_index = FileHashIndex(self.vector_store.hashes_path)
        self._embedding_service: EmbeddingService | None = None
        self._watcher: FileWatcher | None = None
        self._inference = RLock()
        self._updates = RLock()

    @property
    def embedding_service(self) -> EmbeddingService:
        with self._inference:
            if self._embedding_service is None:
                self._embedding_service = EmbeddingService(
                    model_name=self.config.embedding_model, batch_size=self.config.batch_size)
            return self._embedding_service

    def search(self, query, category=None, n_results=5, *, query_prefix=None, version=None):
        if query_prefix is None:
            query_prefix = BGE_QUERY_PREFIX if self.config.embedding_model == "BAAI/bge-base-en-v1.5" else ""
        with self._inference:
            vector = self.embedding_service.encode_text(query, query_prefix=query_prefix)
        return self.vector_store.search(vector, category, n_results, query_text=query, version=version)

    def categorize(self, file_path: Path) -> Literal["vast-data", "general-tech"]:
        relative = file_path.relative_to(self.config.docs_path).as_posix().lower()
        return "vast-data" if "vast" in relative else "general-tech"

    def _relative(self, path: Path) -> str:
        relative = path.relative_to(self.config.docs_path)
        if ".." in relative.parts or not path.resolve().is_relative_to(self.config.docs_path.resolve()):
            raise ValueError(f"File is outside the corpus: {path}")
        return relative.as_posix()

    def index_file(self, file_path: Path) -> bool:
        if not file_path.is_file() or file_path.suffix.lower() not in self.config.allowed_extensions:
            return False
        with self._updates:
            if not self.vector_store.writable:
                return False
            changed = self._index_file(file_path, self.vector_store.hashes())
            if changed:
                self.vector_store.export_hashes()
            return changed

    def _index_file(self, path: Path, hashes: dict[str, str]) -> bool:
        relative = self._relative(path)
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if hashes.get(relative) == digest:
            return False
        # Parsers operate on paths. Give them the exact bytes whose hash we publish.
        with TemporaryDirectory(prefix="vast-rag-source-") as directory:
            snapshot = Path(directory) / path.name
            snapshot.write_bytes(data)
            parsed = self.parser_factory.parse_document(snapshot)
        del data
        category = self.categorize(path)
        chunks = self.chunker.chunk_document(parsed, category)
        for chunk in chunks:
            chunk.metadata.update(source_path=relative,
                                  chunk_id=json.dumps([relative, digest, chunk.chunk_index], ensure_ascii=False))
        with self._inference:
            embedded = self.embedding_service.embed_chunks(chunks) if chunks else []
        if self.hash_index.compute_hash(path) != digest:
            raise RuntimeError(f"File changed during indexing: {relative}")
        self.vector_store.replace(relative, digest, embedded)
        return True

    def index_directory(self, directory: Path | None = None) -> dict:
        root = directory or self.config.docs_path
        stats = dict(total=0, indexed=0, skipped=0, errors=0)
        if not self.vector_store.writable:
            return stats
        with self._updates:
            hashes = self.vector_store.hashes()
            for path in sorted(root.rglob("*")):
                if not path.is_file() or path.suffix.lower() not in self.config.allowed_extensions:
                    continue
                stats["total"] += 1
                try:
                    outcome = "indexed" if self._index_file(path, hashes) else "skipped"
                    stats[outcome] += 1
                except Exception:
                    stats["errors"] += 1
                    logger.exception("Failed to index %s", path)
            if root == self.config.docs_path and root.is_dir():
                missing = [relative for relative in hashes if not (root / relative).is_file()]
                if not stats["total"] or len(missing) * 2 > len(hashes):
                    logger.warning("Skipping deletion reconciliation: %s eligible files, %s of %s indexed files missing",
                                   stats["total"], len(missing), len(hashes))
                else:
                    for relative in missing:
                        try:
                            self.vector_store.replace(relative, None, [])
                        except Exception:
                            stats["errors"] += 1
                            logger.exception("Failed to remove %s", relative)
            self.vector_store.export_hashes()
        return stats

    def handle_file_event(self, file_path: Path, event_type: str, category: str) -> None:
        with self._updates:
            if not self.vector_store.writable:
                return
            if file_path.is_file():
                self.index_file(file_path)
            elif file_path.is_dir():
                self._relative(file_path)
                self.index_directory(file_path)
            elif event_type == "deleted":
                relative = self._relative(file_path)
                for path in self.vector_store.hashes():
                    if path == relative or path.startswith(relative + "/"):
                        self.vector_store.replace(path, None, [])
                self.vector_store.export_hashes()

    def start_watching(self) -> None:
        if self._watcher is not None or not self.vector_store.writable:
            return
        self.config.docs_path.mkdir(parents=True, exist_ok=True)
        self._watcher = FileWatcher(
            self.config.docs_path, self.handle_file_event, self.config.debounce_seconds,
            self.config.allowed_extensions)
        self._watcher.start()

    def stop_watching(self) -> None:
        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None

    def is_watching(self) -> bool:
        return self._watcher is not None and self._watcher.is_running()
