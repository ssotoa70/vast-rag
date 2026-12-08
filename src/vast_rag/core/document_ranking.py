"""Document-level metadata derived from already published Markdown chunks."""
from datetime import datetime, timezone
from pathlib import PurePosixPath
import re

from vast_rag.core.versions import source_version

_HEADER = re.compile(r"^(title|slug|updated|type|published|canonical|tags):\s*(.*)$", re.M)
_SENSITIVE = re.compile(
    r"\b(?:not|never|only|must|required|unsupported|deprecated|cannot|disabled|enabled)\b"
    r"|\b[0-9]+(?:\.[0-9]+)*\b|--[a-z][a-z0-9-]*", re.I,
)


def document_header(text):
    # The Markdown parser drops the YAML delimiters but preserves its field lines.
    first = text.split("\n\n", 1)[0]
    fields = dict(_HEADER.findall(first))
    return fields if "slug" in fields and "title" in fields else {}


def _body(chunks):
    header = document_header(chunks[0])
    body = chunks[0].split("\n\n", 1)[-1] if header else chunks[0]
    previous = chunks[0]
    for chunk in chunks[1:]:
        # Reconstruct the original text instead of counting tokenizer overlap,
        # which can start partway through a word or version identifier.
        tail = previous[-1000:]
        needle = chunk[:min(24, len(chunk))]
        overlap = 0
        start = tail.find(needle) if needle else -1
        while start >= 0:
            if chunk.startswith(tail[start:]):
                overlap = len(tail) - start
                break
            start = tail.find(needle, start + 1)
        body += chunk[overlap:] if overlap else " " + chunk
        previous = chunk
    return re.sub(r"\(see [^)]*\)", "", body.casefold())


def _shingles(text):
    words = re.findall(r"[\w.-]+", text)
    return set(zip(words, words[1:], words[2:]))


def _updated(value):
    try:
        parsed = datetime.fromisoformat(value.strip('"\''))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def preferred_alias(db, path):
    source = PurePosixPath(path)
    if source.suffix != ".md" or source_version(path) == "unversioned":
        return None
    canonical = source.with_stem(source.stem.removesuffix("-1"))
    alternate = canonical.with_stem(canonical.stem + "-1")
    candidates = str(canonical), str(alternate)
    texts = {}
    for candidate, text in db.execute(
        "SELECT path, text FROM chunks WHERE path IN (?, ?) ORDER BY path, ordinal", candidates
    ):
        texts.setdefault(candidate, []).append(text)
    if len(texts) != 2:
        return None
    headers = [document_header(texts[c][0]) for c in candidates]
    if [h.get("slug", "").strip('"\'') for h in headers] != [canonical.stem, alternate.stem]:
        return None
    left, right = (_body(texts[c]) for c in candidates)
    if left != right:
        if set(_SENSITIVE.findall(left)) != set(_SENSITIVE.findall(right)):
            return None
        a, b = _shingles(left), _shingles(right)
        if not a or not b or len(a & b) / len(a | b) < 0.95:
            return None
    newest = max(range(2), key=lambda i: _updated(headers[i].get("updated", "")))
    return candidates[1 - newest], candidates[newest]


def refresh_alias(db, path):
    source = PurePosixPath(path)
    base = source.with_stem(source.stem.removesuffix("-1"))
    alt = base.with_stem(base.stem + "-1")
    db.execute("DELETE FROM rank_aliases WHERE alias IN (?, ?)", (str(base), str(alt)))
    if pair := preferred_alias(db, path):
        db.execute("INSERT INTO rank_aliases VALUES (?, ?)", pair)
