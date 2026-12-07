import numpy as np
import pytest

from vast_rag.core.published_index import PublishedIndex
from vast_rag.core.versions import UnavailableVersionError
from vast_rag.types import DocumentChunk


def publish(index, path, text, ordinal=0):
    category = "vast-data"
    chunk = DocumentChunk(text, dict(source_file=path.rsplit("/", 1)[-1],
                          source_path=path, category=category, chunk_id=path), ordinal)
    index.replace(path, "hash", [(chunk, np.ones(3))])


def test_scope_availability_and_group_representation(tmp_path):
    index = PublishedIndex(tmp_path, "test", hybrid=True)
    for prefix in ("vast-data/5.4/", "vast-data/5.5/", "vast-data/"):
        publish(index, prefix + "qos.md", "QoS connection limits and defaults.")
    vector = np.ones(3)
    scoped = index.search(vector, n_results=5, query_text="VAST 5.5 QoS")
    assert {hit.version for hit in scoped} == {"5.5", "unversioned"}
    groups = index.search(vector, n_results=3, query_text="QoS connection limits")
    assert {hit.version for hit in groups} == {"5.4", "5.5", "unversioned"}
    with pytest.raises(UnavailableVersionError, match="version 5.6 is unavailable"):
        index.search(vector, query_text="VAST 5.6 QoS")


def test_duplicate_recency_material_difference_and_index_demotion(tmp_path):
    index = PublishedIndex(tmp_path, "test", hybrid=True)
    def markdown(slug, body, updated="2026-11-01", kind="article"):
        return f"title: QoS\nslug: {slug}\ntype: {kind}\nupdated: {updated}\n\n{body}"

    root = "vast-data/5.5/"
    body = "QoS limits connections and documents configuration."
    publish(index, root+"network.md", markdown("network", body, "2026-08-01"))
    publish(index, root+"network-1.md", markdown("network-1", body))
    publish(index, root+"features.md", markdown("features", "QoS summary and navigation.", kind="index"))
    publish(index, root+"limits.md", markdown("limits", "QoS requires a default connection limit of 5."))
    publish(index, root+"limits-1.md", markdown("limits-1", "QoS requires a default connection limit of 8."))
    results = index.search(np.ones(3), n_results=10, query_text="QoS connections", version="5.5")
    paths = [hit.source_path for hit in results]
    assert root+"network.md" not in paths and root+"network-1.md" in paths
    assert root+"limits.md" in paths and root+"limits-1.md" in paths
    assert paths.index(root+"features.md") > paths.index(root+"network-1.md")


def test_named_comparison_excludes_other_versions_and_reports_missing(tmp_path):
    from types import SimpleNamespace
    from vast_rag.server import _handle_search

    index = PublishedIndex(tmp_path, "test", hybrid=True)
    for label in ("5.3", "5.4", "5.5"):
        publish(index, f"vast-data/{label}/s3.md", "S3 connection limits and upgrade checks.")
    publish(index, "vast-data/s3.md", "S3 limits and upgrade prerequisites.")
    vector = np.ones(3)
    for query in ("what changed from 5.4 to 5.5 for S3?",
                  "upgrade from 5.4 to 5.5 for S3"):
        hits = index.search(vector, n_results=3, query_text=query)
        assert {hit.version for hit in hits} == {"5.4", "5.5", "unversioned"}

    def search(query, category, count, *, version):
        return index.search(vector, category, count, query_text=query, version=version)

    stub = SimpleNamespace(vector_store=index, search=search)
    result = _handle_search(stub, {"query": "S3 changes from 5.4 to 5.5 and 5.6"})
    assert "Requested version 5.6 is unavailable." in result[0].text
    assert "### 5.4" in result[0].text and "### 5.5" in result[0].text
    assert "### 5.3" not in result[0].text


def test_reader_falls_back_until_writer_rebuilds_aliases(tmp_path):
    from contextlib import closing

    legacy = PublishedIndex(tmp_path, "test", hybrid=True)
    root = "vast-data/5.5/"
    older, newer = root+"network.md", root+"network-1.md"
    base_text = "title: QoS\nslug: network\nupdated: 2026-08-01\n\nQoS connection limits."
    latest_text = "title: QoS\nslug: network-1\nupdated: 2026-11-01\n\nQoS connection limits."
    publish(legacy, older, base_text)
    publish(legacy, newer, latest_text)
    with closing(legacy._connect()) as db, db:
        db.execute("DROP TABLE rank_aliases")

    reader = PublishedIndex(tmp_path, "test", hybrid=True)
    assert not reader.writable
    hits = reader.search(np.ones(3), query_text="QoS")
    assert {hit.source_path for hit in hits} == {older, newer}
    legacy.close()

    writer = PublishedIndex(tmp_path, "test", hybrid=True)
    hits = reader.search(np.ones(3), query_text="QoS")
    assert {hit.source_path for hit in hits} == {newer}
    # Simulate an older writer changing published chunks without updating aliases.
    with closing(writer._connect()) as db, db:
        db.execute("DELETE FROM chunks WHERE path=?", (newer,))
    writer.close()

    restarted = PublishedIndex(tmp_path, "test", hybrid=True)
    with closing(restarted._connect(read_only=True)) as db:
        assert db.execute("SELECT * FROM rank_aliases").fetchall() == []
    assert {hit.source_path for hit in reader.search(np.ones(3), query_text="QoS")} == {older}
