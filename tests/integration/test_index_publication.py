import subprocess
import sys
from unittest.mock import patch

import numpy as np

from vast_rag.config import Config
from vast_rag.indexer import DocumentIndexer


def test_failed_replacement_preserves_prior_chunks_and_counts_error(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    source = docs / "sample.md"
    source.write_text("# First revision")
    indexer = DocumentIndexer(Config(docs_path=docs, data_path=tmp_path / "index"))
    with patch.object(indexer, "_embedding_service") as model:
        model.embed_chunks.side_effect = lambda chunks: [(c, np.ones(3)) for c in chunks]
        assert indexer.index_directory()["indexed"] == 1
        source.write_text("# Replacement")
        with patch.object(indexer.vector_store.chroma, "add_documents", side_effect=OSError):
            stats = indexer.index_directory()
        assert stats == dict(total=1, indexed=0, skipped=0, errors=1)
        saved = indexer.vector_store.get_document_by_source("sample.md", "general-tech")
        assert saved["chunks"][0]["text"] == "First revision"


def test_paths_pagination_and_secondary_process(tmp_path):
    docs = tmp_path / "docs"
    for subdir in ("a", "b"):
        root = docs / subdir
        root.mkdir(parents=True)
        (root / "item.txt").write_text((f"{subdir} sentence. " * 120).strip())
    data = tmp_path / "data"
    indexer = DocumentIndexer(Config(docs_path=docs, data_path=data, chunk_size=100, chunk_overlap=10))
    with patch.object(indexer, "_embedding_service") as model:
        model.embed_chunks.side_effect = lambda chunks: [(c, np.ones(3)) for c in chunks]
        assert indexer.index_directory()["indexed"] == 2
    ambiguous = indexer.vector_store.get_document_by_source("item.txt", "general-tech")
    assert ambiguous["source_paths"] == ["a/item.txt", "b/item.txt"]
    page = indexer.vector_store.get_document_by_source("a/item.txt", "general-tech", limit=1)
    assert page["chunks"][0]["chunk_index"] == 0
    assert page["next_offset"] == 1
    subprocess.run([sys.executable, "-B", "-c", """
import numpy as np
from pathlib import Path
from vast_rag.config import Config
from vast_rag.indexer import DocumentIndexer
import sys

docs, data = map(Path, sys.argv[1:])
reader = DocumentIndexer(Config(docs_path=docs, data_path=data, chunk_size=100, chunk_overlap=10))
assert not reader.vector_store.writable
assert reader.vector_store.chroma is None
assert reader.vector_store.search(np.ones(3), n_results=1)[0].source_path in ("a/item.txt", "b/item.txt")
assert reader.index_directory()["indexed"] == 0
""", str(docs), str(data)], check=True)
    source = docs / "a/item.txt"
    source.unlink()
    indexer.handle_file_event(source, "deleted", "general-tech")
    assert indexer.vector_store.get_document_by_source("a/item.txt", "general-tech") is None
    (docs / "b/item.txt").unlink()
    (docs / "b").rmdir()
    indexer.handle_file_event(docs / "b", "deleted", "general-tech")
    assert indexer.vector_store.get_collection_count("general-tech") == 0


def test_exact_root_path_wins_over_same_basename(tmp_path):
    docs = tmp_path / "docs"
    (docs / "sub").mkdir(parents=True)
    (docs / "a.md").write_text("# Root document")
    (docs / "sub/a.md").write_text("# Child document")
    indexer = DocumentIndexer(Config(docs_path=docs, data_path=tmp_path / "index"))
    with patch.object(indexer, "_embedding_service") as model:
        model.embed_chunks.side_effect = lambda chunks: [(c, np.ones(3)) for c in chunks]
        assert indexer.index_directory()["indexed"] == 2
    root = indexer.vector_store.get_document_by_source("a.md", "general-tech")
    assert root["source_path"] == "a.md"
    assert root["text"] == "Root document"


def test_full_scan_protects_against_empty_and_majority_missing_roots(tmp_path, caplog):
    docs = tmp_path / "docs"
    docs.mkdir()
    for name in ("a.md", "b.md", "c.md"):
        (docs / name).write_text("# Content")
    data = tmp_path / "index"
    indexer = DocumentIndexer(Config(docs_path=docs, data_path=data))
    with patch.object(indexer, "_embedding_service") as model:
        model.embed_chunks.side_effect = lambda chunks: [(c, np.ones(3)) for c in chunks]
        assert indexer.index_directory()["indexed"] == 3
    indexer.vector_store.close()
    moved_root = tmp_path / "replacement"
    moved_root.mkdir()
    indexer = DocumentIndexer(Config(docs_path=moved_root, data_path=data))
    assert indexer.index_directory()["total"] == 0
    (moved_root / "a.md").write_text("# Content")
    assert indexer.index_directory()["total"] == 1
    assert indexer.vector_store.get_collection_count("general-tech") == 3
    assert caplog.text.count("Skipping deletion reconciliation") == 2
