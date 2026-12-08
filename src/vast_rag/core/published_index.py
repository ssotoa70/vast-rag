"""Publish complete document revisions and serve readers without opening Chroma."""
from collections import Counter
from contextlib import closing
import fcntl
import heapq
import json
import logging
import os
import re
from pathlib import Path
import sqlite3
from threading import RLock

import numpy as np

from vast_rag.core.document_ranking import document_header, refresh_alias
from vast_rag.core.vector_store import ChromaDBManager
from vast_rag.core.versions import (UnavailableVersionError, include_version_groups,
                                    requested_versions, source_version)
from vast_rag.types import SearchResult

logger = logging.getLogger(__name__)
CATEGORIES = ("vast-data", "general-tech")
RRF_RANK_CONSTANT = 60
CANDIDATE_MULTIPLIER = 4
MAX_CHUNKS_PER_DOCUMENT = 2
ISSUE_NUMBER = re.compile(r"\bORION-(\d+)\b", re.I)


def lexical_query(text: str) -> str:
    """Build MATCH syntax from individual literal terms, never user operators."""
    terms = dict.fromkeys(re.findall(r"[^\W_]+", text.casefold())[:64])
    return " OR ".join(f'"{term}"' for term in terms)


class PublishedIndex:
    """Chroma serves the writer. Readers scan published vectors in bounded batches."""

    def __init__(self, directory: Path, signature: str, *, hybrid: bool = False):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "fts.sqlite"
        self.hashes_path = directory / "file_hashes.json"
        self.guard = RLock()
        self.hybrid = hybrid
        lock_path = directory / "writer.lock"
        try:
            self._lock_file = lock_path.open("rb")
        except FileNotFoundError:
            try:
                os.close(os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_RDONLY, 0o600))
            except FileExistsError:
                pass
            self._lock_file = lock_path.open("rb")
        self.chroma = None
        try:
            fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._lock_file.close()
        try:
            if self.writable:
                with closing(self._connect()) as db, db:
                    db.executescript("""
                        CREATE TABLE IF NOT EXISTS settings (
                            signature TEXT PRIMARY KEY
                        );
                        CREATE TABLE IF NOT EXISTS files (
                            path TEXT PRIMARY KEY, digest TEXT NOT NULL
                        );
                        CREATE TABLE IF NOT EXISTS chunks (
                            id TEXT PRIMARY KEY, path TEXT NOT NULL, ordinal INTEGER NOT NULL,
                            category TEXT NOT NULL, text TEXT NOT NULL, metadata TEXT NOT NULL,
                            vector BLOB NOT NULL
                        );
                        CREATE INDEX IF NOT EXISTS chunks_by_path ON chunks(path, ordinal);
                    """)
                    db.execute("INSERT INTO settings SELECT ? WHERE NOT EXISTS (SELECT 1 FROM settings)",
                               (signature,))
            with closing(self._connect(read_only=True)) as db:
                if db.execute("SELECT signature FROM settings").fetchone() != (signature,):
                    raise ValueError("v2 index settings changed; rebuild in a new RAG_DATA_PATH")
                if self.hybrid and not self.writable and not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='chunk_fts'"
                ).fetchone():
                    raise RuntimeError(
                        "Hybrid FTS5 index is not initialized. Start one hybrid writer to "
                        "backfill v2, then restart this read-only session."
                    )
            if self.writable:
                self.chroma = ChromaDBManager(str(directory / "chroma_db"))
                if self.hybrid:
                    self._prepare_lexical_index()
                self._prepare_aliases()
                self._reconcile_chroma()
                self.export_hashes()
        except BaseException:
            self.close()
            raise

    @property
    def writable(self):
        return not self._lock_file.closed

    def close(self):
        self._lock_file.close()

    def _connect(self, read_only=False):
        if read_only:
            return sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        return sqlite3.connect(self.path)

    def hashes(self):
        with closing(self._connect(read_only=True)) as db:
            return dict(db.execute("SELECT path, digest FROM files"))

    def export_hashes(self):
        temp = self.hashes_path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.hashes(), sort_keys=True), encoding="utf-8")
        temp.replace(self.hashes_path)

    def _prepare_lexical_index(self):
        with closing(self._connect()) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='chunk_fts'").fetchone():
                return
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE VIRTUAL TABLE chunk_fts USING fts5(
                    text, content='chunks', content_rowid='rowid'
                );
                CREATE TRIGGER chunks_fts_insert AFTER INSERT ON chunks BEGIN
                    INSERT INTO chunk_fts(rowid, text) VALUES (new.rowid, new.text);
                END;
                CREATE TRIGGER chunks_fts_delete AFTER DELETE ON chunks BEGIN
                    INSERT INTO chunk_fts(chunk_fts, rowid, text)
                    VALUES ('delete', old.rowid, old.text);
                END;
                INSERT INTO chunk_fts(chunk_fts) VALUES ('rebuild');
                COMMIT;
            """)

    def _prepare_aliases(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS rank_aliases "
                       "(alias TEXT PRIMARY KEY, preferred TEXT NOT NULL)")
            db.execute("DELETE FROM rank_aliases")
            paths = db.execute("SELECT DISTINCT path FROM chunks WHERE path LIKE '%-1.md'")
            for (path,) in paths:
                refresh_alias(db, path)

    def _resolve_aliases(self, db, rankings):
        paths = list({hit.source_path for ranking in rankings for hit in ranking if hit.source_path})
        if not paths or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='rank_aliases'"
        ).fetchone():
            return rankings
        placeholders = ",".join("?" for _ in paths)
        aliases = dict(db.execute(
            f"SELECT alias, preferred FROM rank_aliases WHERE alias IN ({placeholders})", paths
        ))
        if not aliases:
            return rankings
        resolved = []
        for ranking in rankings:
            hits = {}
            for hit in ranking:
                if preferred := aliases.get(hit.source_path):
                    row = db.execute(
                        "SELECT id, path, category, text, metadata FROM chunks WHERE path=? "
                        "ORDER BY abs(ordinal - (SELECT ordinal FROM chunks WHERE id=?)), ordinal LIMIT 1",
                        (preferred, hit.chunk_id),
                    ).fetchone()
                    if row:
                        hit = self._result(row, hit.score)
                hits.setdefault(hit.chunk_id, hit)
            resolved.append(list(hits.values()))
        return resolved

    def _reconcile_chroma(self):
        with closing(self._connect(read_only=True)) as db:
            active = {row[0] for row in db.execute("SELECT id FROM chunks")}
        for category in CATEGORIES:
            collection = self.chroma._get_collection(category)
            stale = set(collection.get(include=[])["ids"]) - active
            if stale:
                ids = sorted(stale)
                for offset in range(0, len(ids), 1000):
                    collection.delete(ids=ids[offset:offset + 1000])

    def replace(self, path, digest, chunks):
        if not self.writable:
            raise PermissionError("Only the index writer can publish documents")
        additions = [
            (chunk.metadata["chunk_id"], path, chunk.chunk_index, chunk.metadata["category"],
             chunk.text, json.dumps(chunk.metadata), vector.astype("<f4", copy=False).tobytes())
            for chunk, vector in chunks
        ]
        with self.guard:
            if chunks:
                self.chroma.add_documents(chunks)
            with closing(self._connect()) as db, db:
                old = list(db.execute("SELECT id, category FROM chunks WHERE path=?", (path,)))
                db.execute("DELETE FROM chunks WHERE path=?", (path,))
                db.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?)", additions)
                if digest is None:
                    db.execute("DELETE FROM files WHERE path=?", (path,))
                else:
                    db.execute("INSERT OR REPLACE INTO files VALUES (?,?)", (path, digest))
                refresh_alias(db, path)
            retained = {row[0] for row in additions}
            for category in CATEGORIES:
                stale = [chunk_id for chunk_id, cat in old if cat == category and chunk_id not in retained]
                if stale:
                    try:
                        self.chroma._get_collection(category).delete(ids=stale)
                    except Exception:
                        logger.exception("Could not retire a Chroma revision for %s", path)

    def get_collection_count(self, category):
        with closing(self._connect(read_only=True)) as db:
            return db.execute("SELECT count(*) FROM chunks WHERE category=?", (category,)).fetchone()[0]

    def search(self, query_embedding, category=None, n_results=5, *, query_text=None, version=None):
        with self.guard, closing(self._connect(read_only=True)) as db:
            db.execute("BEGIN")
            requested = requested_versions(query_text or "", version)
            excluded = ()
            if requested:
                versions = self._indexed_versions(db, category)
                if versions.isdisjoint(requested):
                    available = ", ".join(sorted(versions)) or "none"
                    label = ", ".join(requested)
                    message = (f"Requested version {label} is unavailable" if len(requested) == 1
                               else f"Requested versions {label} are unavailable")
                    raise UnavailableVersionError(f"{message}. Indexed versions: {available}.")
                excluded = tuple(sorted(versions - {*requested, "unversioned"}))
            issues = ISSUE_NUMBER.findall(query_text or "") if self.hybrid else []
            if issues:
                # An issue number is a lookup: similar-looking passages are wrong answers.
                phrases = " OR ".join(f'"orion {number}"' for number in dict.fromkeys(issues))
                cited = self._lexical_search(db, phrases, category, n_results * CANDIDATE_MULTIPLIER, excluded)
                return self._fuse([], cited, n_results)
            match = lexical_query(query_text) if self.hybrid and query_text else ""
            if not match:
                return self._dense_search(db, query_embedding, category, n_results, excluded)
            count = n_results * CANDIDATE_MULTIPLIER
            dense = self._dense_search(db, query_embedding, category, count, excluded)
            lexical = self._lexical_search(db, match, category, count, excluded)
            dense, lexical = self._resolve_aliases(db, (dense, lexical))
            indexes = self._index_pages(db, dense, lexical)
            if len(requested) == 1:
                return self._fuse(dense, lexical, n_results, indexes)
            common = {hit.chunk_id for hit in dense} & {hit.chunk_id for hit in lexical}
            evidence = {hit.version for hit in dense if hit.chunk_id in common}
            if requested:
                dense_versions = {hit.version for hit in dense}
                evidence.update(dense_versions & {hit.version for hit in lexical} & set(requested))
            ranked = self._fuse(dense, lexical, count * 2, indexes)
            return include_version_groups(ranked, evidence, n_results)

    def indexed_versions(self, category=None):
        with closing(self._connect(read_only=True)) as db:
            return self._indexed_versions(db, category)

    @staticmethod
    def _indexed_versions(db, category):
        if category:
            rows = db.execute("SELECT DISTINCT path FROM chunks WHERE category=?", (category,))
        else:
            rows = db.execute("SELECT DISTINCT path FROM chunks")
        return {source_version(path) for (path,) in rows}

    @staticmethod
    def _filters(category, excluded):
        conditions = ["chunks.category=?"] if category else []
        params = [category] if category else []
        for version in excluded:
            conditions.append("chunks.path NOT GLOB ?")
            params.append(f"vast-data/{version}/*")
        return conditions, params

    def _dense_search(self, db, query_embedding, category, count, excluded=()):
        if not excluded and self.chroma is not None and self.writable:
            results = self.chroma.search(query_embedding, category, count)
            active = {
                hit.chunk_id for hit in results
                if db.execute("SELECT 1 FROM chunks WHERE id=?", (hit.chunk_id,)).fetchone()
            }
            if len(results) == count and len(active) == count:
                return results
        return self._exact_search(db, query_embedding, category, count, excluded)

    def _lexical_search(self, db, match, category, count, excluded=()):
        conditions, params = self._filters(category, excluded)
        where = " AND ".join(["chunk_fts MATCH ?", *conditions])
        rows = db.execute(
            "SELECT chunks.id, chunks.path, chunks.category, chunks.text, chunks.metadata"
            " FROM chunk_fts JOIN chunks ON chunks.rowid=chunk_fts.rowid"
            f" WHERE {where} ORDER BY rank, chunks.id LIMIT ?",
            [match, *params, count],
        )
        return [self._result(row, 0.0) for row in rows]

    @staticmethod
    def _index_pages(db, *rankings):
        paths = list({hit.source_path for ranking in rankings for hit in ranking
                      if hit.source_path and hit.source_path.endswith(".md")})
        if not paths:
            return set()
        placeholders = ",".join("?" for _ in paths)
        return {path for path, text in db.execute(
            f"SELECT path, text FROM chunks WHERE ordinal=0 AND path IN ({placeholders})", paths
        ) if document_header(text).get("type", "").strip('"\'') == "index"}

    @staticmethod
    def _fuse(dense, lexical, count, index_pages=frozenset()):
        scores = Counter()
        hits = {}
        for ranking in (dense, lexical):
            for rank, hit in enumerate(ranking, 1):
                scores[hit.chunk_id] += 1 / (RRF_RANK_CONSTANT + rank)
                hits[hit.chunk_id] = hit
        by_document = Counter()
        results = []
        def rank_key(chunk_id):
            penalty = 0.8 if hits[chunk_id].source_path in index_pages else 1.0
            return -scores[chunk_id] * penalty, chunk_id

        for chunk_id in sorted(scores, key=rank_key):
            hit = hits[chunk_id]
            if by_document[hit.source_path] >= MAX_CHUNKS_PER_DOCUMENT:
                continue
            by_document[hit.source_path] += 1
            hit.score = scores[chunk_id]
            results.append(hit)
            if len(results) == count:
                break
        return results

    @staticmethod
    def _result(row, score):
        chunk_id, path, category, text, metadata = row
        fields = json.loads(metadata)
        return SearchResult(text, fields["source_file"], fields.get("page_number"),
                            fields.get("section"), score, category, path, chunk_id)

    def _exact_search(self, db, vector, category, count, excluded=()):
        conditions, params = self._filters(category, excluded)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        cursor = db.execute("SELECT id, vector FROM chunks" + where, params)
        best = []
        vector = vector.astype("<f4", copy=False)
        while batch := cursor.fetchmany(128):
            matrix = np.frombuffer(b"".join(blob for _, blob in batch), dtype="<f4").reshape(-1, vector.size)
            delta = matrix - vector
            distances = np.einsum("ij,ij->i", delta, delta)
            best = heapq.nsmallest(count, best + [(float(d), chunk_id) for d, (chunk_id, _) in zip(distances, batch)])
        results = []
        for distance, chunk_id in best:
            row = db.execute(
                "SELECT id, path, category, text, metadata FROM chunks WHERE id=?", (chunk_id,)
            ).fetchone()
            results.append(self._result(row, 1 / (1 + distance)))
        return results

    def get_document_by_source(self, source_file, category, *, offset=0, limit=10):
        if offset < 0 or not 1 <= limit <= 20:
            raise ValueError("offset must be nonnegative and limit must be between 1 and 20")
        with closing(self._connect(read_only=True)) as db:
            db.execute("BEGIN")
            exact = db.execute(
                "SELECT 1 FROM chunks WHERE path=? AND category=? LIMIT 1",
                (source_file, category),
            ).fetchone()
            options = [source_file] if exact else [
                path for (path,) in db.execute(
                    "SELECT DISTINCT path FROM chunks WHERE category=? ORDER BY path", (category,)
                ) if Path(path).name == source_file
            ]
            if not options:
                return None
            if len(options) > 1:
                return {"source": source_file, "ambiguous": True, "source_paths": options[:20],
                        "total_matches": len(options)}
            path = options[0]
            rows = list(db.execute(
                "SELECT id, text, metadata, ordinal FROM chunks WHERE path=? AND category=? "
                "ORDER BY ordinal LIMIT ? OFFSET ?", (path, category, limit+1, offset)
            ))
        chunks = [dict(id=i, text=text, metadata=json.loads(meta), chunk_index=ordinal)
                  for i, text, meta, ordinal in rows[:limit]]
        return {"source": Path(path).name, "source_path": path, "version": source_version(path), "offset": offset,
                "next_offset": offset+limit if len(rows)>limit else None, "chunks": chunks,
                **({key: chunks[0][key] for key in ("id", "text", "metadata")} if chunks else {})}
