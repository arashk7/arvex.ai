"""Hybrid local retrieval. Optional genuine semantic embeddings; no remote upload."""

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re

from .security import ArasError, checked_path, file_lock, require


def terms(text):
    return re.findall(r"\w+", text.casefold(), flags=re.UNICODE)


class LocalEmbeddings:
    def __init__(self, model):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError:
            raise ArasError("Semantic search requires: pip install '.[semantic]'") from None
        try:
            self.model = SentenceTransformer(model, local_files_only=True, trust_remote_code=False)
        except Exception:
            raise ArasError("Embedding model is not cached. Download it explicitly as described in README.") from None
        self.name = model

    def encode(self, text):
        return self.model.encode(text, normalize_embeddings=True).tolist()


def cosine(left, right):
    if len(left) != len(right) or not left:
        return 0.0
    denominator = math.sqrt(sum(x*x for x in left) * sum(x*x for x in right))
    return sum(a*b for a, b in zip(left, right)) / denominator if denominator else 0.0


def chunks(text, target=1200):
    # Preserve headings with their following paragraphs and bound long paragraphs.
    heading, current = "", ""
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if paragraph.startswith("#") and "\n" not in paragraph:
            if current:
                yield current
                current = ""
            heading = paragraph + "\n\n"
            continue
        for start in range(0, len(paragraph), target):
            piece = paragraph[start:start+target]
            if current and len(current) + len(piece) > target:
                yield current
                current = ""
            current = current + "\n\n" + piece if current else heading + piece
    if current:
        yield current


def import_document(store, context, filename, embedder=None):
    with file_lock(checked_path(store.platform.locks, "agent-" + store.agent_id + ".lock"), blocking=False):
        return _import_document(store, context, filename, embedder)


def _import_document(store, context, filename, embedder):
    require(store.agent, "knowledge.import", context)
    path = Path(filename).expanduser()
    if path.suffix.lower() not in {".txt", ".md"}:
        raise ArasError("Version 0.1 imports UTF-8 .txt and .md files.")
    if path.is_symlink() or not path.is_file():
        raise ArasError("Choose a regular source file, not a symbolic link.")
    if path.stat().st_size > 2_000_000:
        raise ArasError("Source exceeds the 2 MB import limit.")
    try:
        with path.open("rb") as stream:
            raw = stream.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ArasError("Source exceeds the 2 MB import limit.")
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise ArasError("Could not read a UTF-8 source file.") from None
    digest = hashlib.sha256(raw).hexdigest()
    source_key = str(path.resolve())
    # Use the canonical source path for replacement, basename for prompt citations.
    pieces = list(chunks(text))
    if not pieces:
        raise ArasError("Document has no text to index.")
    prepared = []
    from .storage import uid
    import time
    for index, piece in enumerate(pieces, 1):
        provenance = json.dumps({"path": source_key, "name": path.name, "sha256": digest, "chunk": index})
        vector = embedder.encode(piece) if embedder else None
        prepared.append((uid(), context.audience, "knowledge", piece, provenance, time.time(),
                         json.dumps(vector) if vector is not None else None,
                         embedder.name if embedder else None))
    # Publish all chunks atomically; old versions disappear from both indexes.
    with store.db() as db:
        old = db.execute("SELECT id,source FROM notes WHERE audience=? AND kind='knowledge'",
                         (context.audience,)).fetchall()
        for row in old:
            try:
                same = json.loads(row["source"]).get("path") == source_key
            except (ValueError, AttributeError):
                same = False
            if same:
                db.execute("DELETE FROM notes_fts WHERE id=?", (row["id"],))
                db.execute("DELETE FROM notes WHERE id=?", (row["id"],))
        db.executemany("INSERT INTO notes VALUES(?,?,?,?,?,?,?,?)", prepared)
        db.executemany("INSERT INTO notes_fts(id,text) VALUES(?,?)", [(r[0], r[3]) for r in prepared])
    store.audit(context, "knowledge.import", digest)
    return len(prepared)


def retrieve(store, context, query, limit=6, budget=7000, embedder=None):
    rows = []
    agent = store.agent
    # Denied collections never enter candidate scoring or embedding context.
    if "memory.read" in agent["permissions"]:
        rows.extend(store.notes(context, "memory"))
    if "knowledge.read" in agent["permissions"]:
        rows.extend(store.notes(context, "knowledge"))
    query_terms = terms(query)
    if not rows or not query_terms:
        return []
    document_terms = [Counter(terms(row["text"])) for row in rows]
    length_average = sum(sum(c.values()) for c in document_terms) / len(rows) or 1
    frequencies = {term: sum(term in c for c in document_terms) for term in set(query_terms)}
    lexical = []
    for row, count in zip(rows, document_terms):
        score, length = 0.0, sum(count.values())
        for term in set(query_terms):
            frequency = count[term]
            if frequency:
                idf = math.log(1 + (len(rows)-frequencies[term]+0.5)/(frequencies[term]+0.5))
                score += idf * frequency * 2.2 / (frequency + 1.2*(0.25+0.75*length/length_average))
        if score:
            lexical.append((score, row))
    lexical.sort(key=lambda item: item[0], reverse=True)
    semantic = []
    if embedder:
        vector = embedder.encode(query)
        for row in rows:
            if row["embedding"] and row["embedding_model"] == embedder.name:
                score = cosine(vector, json.loads(row["embedding"]))
                if score >= 0.3:
                    semantic.append((score, row))
        semantic.sort(key=lambda item: item[0], reverse=True)
    scores, candidates = {}, {}
    for ranking in (lexical, semantic):
        for rank, (_, row) in enumerate(ranking[:40], 1):
            key = row["id"]
            scores[key] = scores.get(key, 0) + 1 / (60+rank)
            candidates[key] = row
    # A small phrase bonus reranks exact matches without burying semantic results.
    phrase = " ".join(query_terms)
    for key, row in candidates.items():
        if len(query_terms) > 1 and phrase in " ".join(terms(row["text"])):
            scores[key] += 0.005
    output, used = [], 0
    for key in sorted(scores, key=lambda key: (scores[key], candidates[key]["created"]), reverse=True):
        row = dict(candidates[key])
        if used + len(row["text"]) > budget:
            continue
        used += len(row["text"])
        row["citation"] = f"S{len(output)+1}"
        row["score"] = round(scores[key], 6)
        for field in ("embedding", "embedding_model", "audience"):
            row.pop(field, None)
        if row["kind"] == "knowledge":
            source = json.loads(row["source"])
            row["source"] = f"{source['name']} — chunk {source['chunk']}"
        output.append(row)
        if len(output) >= limit:
            break
    return output
