import numpy as np

from vast_rag.core.published_index import PublishedIndex
from vast_rag.types import DocumentChunk


def publish(index, path, text, vector):
    chunk = DocumentChunk(text, dict(source_file=path.rsplit("/", 1)[-1], source_path=path,
                          category="vast-data", chunk_id=path), 0)
    index.replace(path, "hash", [(chunk, np.array(vector, dtype="float32"))])


def test_issue_number_returns_only_passages_that_cite_it(tmp_path):
    index = PublishedIndex(tmp_path, "test", hybrid=True)
    for n in range(12):
        publish(index, f"vast-data/5.5/a{n:02}.md", f"ORION-1000{n:02}: another fix.", [1, 0, 0])
    publish(index, "vast-data/5.5/zz.md", "ORION-424242: the wanted fix.", [0, 1, 0])
    query = np.array([1, 0, 0], dtype="float32")

    for text in ("ORION-424242", "what is orion-424242 about?"):
        hits = index.search(query, n_results=2, query_text=text)
        assert [hit.source_path for hit in hits] == ["vast-data/5.5/zz.md"]
    assert index.search(query, n_results=2, query_text="ORION-999999") == []
