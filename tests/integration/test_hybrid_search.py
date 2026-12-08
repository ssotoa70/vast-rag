import numpy as np

from vast_rag.core.published_index import PublishedIndex, lexical_query
from vast_rag.types import DocumentChunk


def test_fts_quotes_cli_terms_and_tracks_transactional_replacements(tmp_path):
    assert lexical_query('clush -g cnodes') == '"clush" OR "g" OR "cnodes"'
    assert lexical_query('NEAR("clush", *)') == '"near" OR "clush"'
    index = PublishedIndex(tmp_path, "test", hybrid=True)

    def publish(path, digest, texts, category="general-tech"):
        chunks = [(DocumentChunk(text, dict(
            source_file=path, source_path=path, category=category, chunk_id=f"{path}:{digest}:{i}"
        ), i), np.ones(3)) for i, text in enumerate(texts)]
        index.replace(path, digest, chunks)

    publish("a.md", "before", ["clush -g cnodes", "clush commands", "clush usage"])
    publish("b.md", "before", ["clush target"], "vast-data")
    assert len(index.search(np.ones(3), n_results=10, query_text="clush -g cnodes")) == 3
    with index._connect(read_only=True) as db:
        assert [item.source_path for item in index._lexical_search(
            db, lexical_query("clush -g cnodes"), "general-tech", 10
        )] == ["a.md", "a.md", "a.md"]
    publish("a.md", "after", ["replacement"])
    index.replace("b.md", None, [])
    with index._connect(read_only=True) as db:
        assert index._lexical_search(db, lexical_query("clush -g cnodes"), None, 10) == []


def test_checkpoint_two_reader_refuses_until_writer_backfills(tmp_path):
    import pytest

    legacy = PublishedIndex(tmp_path, "test")
    chunk = DocumentChunk("clush cnodes", dict(
        source_file="a.md", source_path="a.md", category="general-tech", chunk_id="first"
    ), 0)
    legacy.replace("a.md", "abc", [(chunk, np.ones(3))])
    with pytest.raises(RuntimeError, match="hybrid writer to backfill"):
        PublishedIndex(tmp_path, "test", hybrid=True)
    legacy.close()
    writer = PublishedIndex(tmp_path, "test", hybrid=True)
    reader = PublishedIndex(tmp_path, "test", hybrid=True)
    assert writer.writable and not reader.writable
    with reader._connect(read_only=True) as db:
        assert db.execute("SELECT count(*) FROM chunk_fts WHERE chunk_fts MATCH ?",
                          ('"cnodes"',)).fetchone() == (1,)


def test_hybrid_handles_punctuation_operators_and_empty_input(tmp_path):
    index = PublishedIndex(tmp_path, "test", hybrid=True)
    chunk = DocumentChunk("g n clush not", dict(
        source_file="a.md", source_path="a.md", category="general-tech", chunk_id="first"
    ), 0)
    index.replace("a.md", "abc", [(chunk, np.ones(3))])
    for text in ("g -n", '"clush"', "*", "NOT", "", "!?!()", '") OR *'):
        assert index.search(np.ones(3), query_text=text)[0].source_path == "a.md"
