"""Version labels inferred from corpus paths and search requests."""
import re
from functools import lru_cache
from pathlib import PurePosixPath

_VERSION = re.compile(r"[0-9]+\.[0-9]+")
_QUERY_VERSION = re.compile(r"(?<![\w.])v?(\d+\.\d+)(?:\.\d+)?(?![\w.])", re.I)


@lru_cache(maxsize=4096)
def source_version(path: str | None) -> str:
    parts = PurePosixPath(path or "").parts
    if len(parts) >= 3 and parts[0] == "vast-data" and _VERSION.fullmatch(parts[1]):
        return parts[1]
    return "unversioned"


class UnavailableVersionError(ValueError):
    """An explicit platform version has no results in the selected corpus."""


def requested_versions(query: str, explicit: str | None = None) -> tuple[str, ...]:
    if explicit is not None:
        if explicit == "unversioned":
            return (explicit,)
        match = _QUERY_VERSION.fullmatch(explicit.strip())
        if not match:
            raise ValueError("version must be a platform release such as 5.5")
        return (match[1],)

    matches = []
    previous_end = 0
    for match in _QUERY_VERSION.finditer(query):
        before = query[:match.start()].lower()
        after = query[match.end():].lower()
        if re.match(r"\s*(?:[kmgtpe]i?b|ms|gbps|ghz|%)(?=\W|$)", after):
            continue
        platform_comparison = False
        if matches and re.fullmatch(r"\s*(?:to|vs|versus|and)\s+", query[previous_end:match.start()], re.I):
            previous_major = matches[-1].split(".", 1)[0]
            major = match[1].split(".", 1)[0]
            platform_comparison = (major == previous_major or len(previous_major) <= 3
                                   and match[1] == f"{int(previous_major) + 1}.0")
        # Bare releases, explicit wording, adjacent comparisons and VAST 5.x shorthand.
        if (not before.strip() and (not after.strip() or match[1].startswith("5."))
                or re.search(r"\b(?:vast(?:\s+(?:cluster|data))?|version|release|v)\s*$", before)
                or platform_comparison
                or match[1].startswith("5.") and not re.search(r"\b(?:csi|nfs|python|smb|sdk)\s*$", before)):
            matches.append(match[1])
            previous_end = match.end()
    return tuple(dict.fromkeys(matches))


def include_version_groups(ranked, relevant_versions, limit):
    """Reserve a slot for each version with evidence in the candidate pool."""
    leaders = {}
    for result in ranked:
        if result.version in relevant_versions:
            leaders.setdefault(result.version, result.chunk_id)
    reserved = set(list(leaders.values())[:limit])
    selected = reserved.copy()
    for result in ranked:
        if len(selected) >= limit:
            break
        selected.add(result.chunk_id)
    return [result for result in ranked if result.chunk_id in selected]
