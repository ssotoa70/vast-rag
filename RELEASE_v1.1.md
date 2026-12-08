# Local RAG v1.1.0 Release Notes

**Release Date**: December 7, 2026

## What's New

### Version-aware search
- Documents under `vast-data/<major.minor>/` are labeled with that VAST release; everything else is `unversioned`.
- A release named in the query (`VAST 5.5 ...`) scopes the results to it. `search_docs` also accepts an optional `version` argument that overrides the query.
- With no release named, or several, results are grouped by version so differences can be compared. The server returns the evidence per version; the calling model writes the comparison.
- A requested release with no indexed documents is reported as unavailable instead of being silently replaced by another.

### Hybrid retrieval
- Vector similarity and SQLite FTS5 keyword search, combined with reciprocal rank fusion, with at most two chunks per document. Exact flags, error codes and identifiers are now found reliably.
- Queries use the BGE retrieval instruction.
- A query naming an `ORION-` issue number returns only passages that cite it, or no results if none do.

### Less noise
- Near-identical Markdown pages are collapsed into one result.
- Index and table-of-contents pages rank below content pages.

### Indexing and reliability
- One writer per data directory; other sessions read the published index without starting a watcher.
- Chunk sizes are measured with the embedding model's tokenizer; default batch size is 16.
- The watcher handles edits, moves and deletions.
- A missing or mostly empty documents folder no longer wipes the index.
- `get_document` returns ordered, paginated chunks and accepts an exact `source_path`.

## Upgrading from v1.0

- The index moves to `~/.claude/rag-data/v2/` and is built on first start. The old index is left untouched.
- Close all running sessions first, then start one and let indexing finish.
- Scores are now rank-fusion values (about 0.016 to 0.033), not 0-1 similarity.
- Rollback: see "Rebuild and rollback" in the README.

## Known Limitations

- Queries with no relevant document still return results.
- A reader session does not take over if the writer exits; restart it.
- Broad comparison queries can include weakly related results.

## Testing

Run unit tests with `pytest tests/unit`, and integration tests with `python tests/run_integration.py`.
