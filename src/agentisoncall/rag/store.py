"""Retrieval over runbooks and postmortems.

Two interchangeable stores with the same `search(query, k)` interface:

* BM25Store - pure Python, zero setup; used in tests and as the default.
* PgVectorStore - PostgreSQL + pgvector with a local sentence-transformers
  embedding model (nothing leaves the machine). Enabled when DATABASE_URL is
  set and the optional deps are installed (`pip install -e .[rag]`).

`hybrid` in PgVectorStore combines vector similarity with BM25 rank, which
works better than either alone on short, jargon-heavy SRE queries.
"""
import math
import re
from collections import Counter
from pathlib import Path

_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = set("the a an and or of to in on for is are be with this that it as at by from if when then".split())


def tokenize(text):
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


def load_chunks(kb_dir):
    """Split every markdown file into chunks at level-2 headings."""
    chunks = []
    kb_dir = Path(kb_dir)
    for f in sorted(kb_dir.rglob("*.md")):
        text = f.read_text()
        doc_title = next((l[2:].strip() for l in text.splitlines() if l.startswith("# ")), f.stem)
        parts = re.split(r"\n(?=## )", text)
        for part in parts:
            title = part.splitlines()[0].lstrip("# ").strip() if part.strip() else doc_title
            body = part.strip()
            if len(body) < 40:
                continue
            chunks.append({"source": str(f.relative_to(kb_dir)), "title": f"{doc_title} / {title}" if title != doc_title else title,
                           "text": body})
    return chunks


class BM25Store:
    def __init__(self, chunks, k1=1.4, b=0.75):
        self.chunks = chunks
        self.docs = [tokenize(c["title"] + " " + c["text"]) for c in chunks]
        self.df = Counter(t for d in self.docs for t in set(d))
        self.avgdl = sum(map(len, self.docs)) / max(1, len(self.docs))
        self.k1, self.b = k1, b
        self.tf = [Counter(d) for d in self.docs]

    @classmethod
    def from_dir(cls, kb_dir):
        return cls(load_chunks(kb_dir))

    def scores(self, query):
        q = tokenize(query)
        n = len(self.docs)
        out = []
        for i, d in enumerate(self.docs):
            s = 0.0
            for t in q:
                if t not in self.tf[i]:
                    continue
                idf = math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                f = self.tf[i][t]
                s += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(d) / self.avgdl))
            out.append(s)
        return out

    def search(self, query, k=3):
        sc = self.scores(query)
        top = sorted(range(len(sc)), key=lambda i: -sc[i])[:k]
        return [{**self.chunks[i], "score": sc[i]} for i in top if sc[i] > 0]


class PgVectorStore:
    """chunks table: id, source, title, text, embedding vector(384)."""

    def __init__(self, database_url, model_name="sentence-transformers/all-MiniLM-L6-v2", kb_dir=None):
        import psycopg  # noqa: F401  (optional dependency)
        from sentence_transformers import SentenceTransformer
        self.url = database_url
        self.model = SentenceTransformer(model_name)
        self.bm25 = BM25Store.from_dir(kb_dir) if kb_dir else None

    def _conn(self):
        import psycopg
        from pgvector.psycopg import register_vector
        conn = psycopg.connect(self.url, autocommit=True)
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(conn)
        return conn

    def index(self, chunks):
        embs = self.model.encode([c["title"] + "\n" + c["text"] for c in chunks], normalize_embeddings=True)
        with self._conn() as conn:
            conn.execute("DROP TABLE IF EXISTS kb_chunks")
            conn.execute("CREATE TABLE kb_chunks (id serial primary key, source text, title text, text text, embedding vector(%d))"
                         % embs.shape[1])
            with conn.cursor() as cur:
                for c, e in zip(chunks, embs):
                    cur.execute("INSERT INTO kb_chunks (source, title, text, embedding) VALUES (%s,%s,%s,%s)",
                                (c["source"], c["title"], c["text"], e))
        return len(chunks)

    def search(self, query, k=3):
        q = self.model.encode([query], normalize_embeddings=True)[0]
        with self._conn() as conn:
            rows = conn.execute("SELECT source, title, text, 1 - (embedding <=> %s) AS sim FROM kb_chunks "
                                "ORDER BY embedding <=> %s LIMIT %s", (q, q, k * 3)).fetchall()
        cands = [{"source": r[0], "title": r[1], "text": r[2], "score": float(r[3])} for r in rows]
        if self.bm25:  # reciprocal-rank fusion with BM25
            bm = {(h["source"], h["title"]): r for r, h in enumerate(self.bm25.search(query, k=k * 3))}
            for r, c in enumerate(cands):
                c["score"] = 1 / (60 + r) + (1 / (60 + bm[(c["source"], c["title"])]) if (c["source"], c["title"]) in bm else 0)
            cands.sort(key=lambda c: -c["score"])
        return cands[:k]


def get_store(settings):
    if settings.database_url:
        try:
            return PgVectorStore(settings.database_url, kb_dir=settings.kb_dir)
        except ImportError:
            pass
    return BM25Store.from_dir(settings.kb_dir)
