import pytest

from vast_rag.core.versions import requested_versions, source_version


@pytest.mark.parametrize(("query", "expected"), [
    ("VAST Cluster 5.5.2 on Azure", ("5.5",)),
    ("5.5.0 SP3 ORION-000000", ("5.5",)),
    ("upgrade from 5.4 to VAST 5.5", ("5.4", "5.5")),
    ("compare VAST 5.4 vs 5.5", ("5.4", "5.5")),
    ("compare VAST 5.5 to 6.0", ("5.5", "6.0")),
    ("VAST 5.5 with TLS 1.2 and 1.3 for NFS", ("5.5",)),
    ("VAST 5.5 and 1.3", ("5.5",)),
    ("NFSv4.2 and address 10.5.5.2", ()),
    ("What about 5.5 TB?", ()),
    ("NFS 5.5", ()),
    ("What's new in VAST 5.6?", ("5.6",)),
])
def test_infer_platform_release_without_matching_unrelated_numbers(query, expected):
    assert requested_versions(query) == expected


def test_explicit_and_path_versions():
    assert requested_versions("VAST 5.5", "5.4") == ("5.4",)
    assert source_version("vast-data/5.5/details.md") == "5.5"
    assert source_version("vast-data/misc/5.5/details.md") == "unversioned"
