"""Bounded local retrieval over a portable agent's knowledge directory."""

from hashlib import sha256

import sqlite_vec

from .memory import _VECTOR_SIZE, _vector, _words
from .registry import resource_files
from .settings import ArvexError


DOCUMENT_TYPES = {".txt", ".md", ".csv", ".json", ".rst"}
MAX_CORPUS = 4 * 1024 * 1024
CHUNK = 900


def retrieve(db, directory, query):
    root = directory / "knowledge"
    if not root.exists() and not root.is_symlink():
        return []
    files = [source for source in resource_files(root) if source.suffix.lower() in DOCUMENT_TYPES]
    if sum(source.stat().st_size for source in files) > MAX_CORPUS or len(files) > 160:
        raise ArvexError("The local knowledge index supports up to 160 documents and 4 MiB of text.")
    terms = [word[:80] for word in _words(query)[:16]]
    if not files or not terms:
        return []
    documents = [(file.relative_to(root).as_posix(), file.read_bytes()) for file in files]
    fingerprint = sha256()
    for name, contents in documents:
        fingerprint.update(name.encode() + b"\x00" + sha256(contents).digest())
    digest = fingerprint.hexdigest()
    db.execute("CREATE TABLE IF NOT EXISTS knowledge_index (id INTEGER PRIMARY KEY, digest TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS knowledge_chunks (id INTEGER PRIMARY KEY, source TEXT, offset INTEGER, text TEXT)")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_search USING fts5(text, content='')")
    db.enable_load_extension(True)
    try:
        sqlite_vec.load(db)
    finally:
        db.enable_load_extension(False)
    db.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_vectors USING vec0(embedding float[{_VECTOR_SIZE}] distance_metric=cosine)")
    if db.execute("SELECT digest FROM knowledge_index WHERE id=1").fetchone() != (digest,):
        db.execute("DELETE FROM knowledge_chunks")
        db.execute("INSERT INTO knowledge_search(knowledge_search) VALUES ('delete-all')")
        db.execute("DELETE FROM knowledge_vectors")
        for name, contents in documents:
            try:
                text = contents.decode("utf-8")
            except UnicodeDecodeError:
                raise ArvexError(f"Knowledge file must be UTF-8: {name}") from None
            for offset in range(0, len(text), CHUNK - 140):
                chunk = text[offset:offset + CHUNK].strip()
                if not chunk:
                    continue
                row = db.execute("INSERT INTO knowledge_chunks(source, offset, text) VALUES (?,?,?)", (name, offset, chunk)).lastrowid
                db.execute("INSERT INTO knowledge_search(rowid, text) VALUES (?,?)", (row, chunk))
                if (vector := _vector(_words(chunk))) is not None:
                    db.execute("INSERT INTO knowledge_vectors(rowid, embedding) VALUES (?,?)", (row, vector))
        db.execute("INSERT OR REPLACE INTO knowledge_index VALUES (1,?)", (digest,))
    ranking = {}
    lexical = db.execute("SELECT rowid FROM knowledge_search WHERE knowledge_search MATCH ? ORDER BY rank LIMIT 12",
                         (" OR ".join(f'"{word}"' for word in terms),))
    vector = _vector(terms)
    semantic = db.execute("SELECT rowid FROM knowledge_vectors WHERE embedding MATCH ? AND k=12 AND distance<0.92 ORDER BY distance", (vector,)) if vector is not None else ()
    for source in (lexical, semantic):
        for rank, (row,) in enumerate(source):
            ranking[row] = ranking.get(row, 0) + 1 / (10 + rank)
    result = []
    for row in sorted(ranking, key=ranking.get, reverse=True)[:5]:
        source, offset, text = db.execute("SELECT source, offset, text FROM knowledge_chunks WHERE id=?", (row,)).fetchone()
        result.append({"source": "knowledge/" + source, "offset": offset, "text": text})
    return result
