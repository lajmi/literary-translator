"""Approved translations as examples for new requests (Phase 5).

The English source of every approved segment is embedded with a local embedding
model (bge-m3 via Ollama ``/api/embed``, on the CPU so the translation model keeps
the GPU) and stored as a float32 BLOB with the model name and dimension.
Embedding is incremental: only approved segments without a vector, or whose
vector came from another model or another source text, are sent.

Retrieval is cosine similarity in pure Python (vectors are stored normalised, so
it is a dot product); that is fast enough up to about ``MAX_VECTORS`` vectors.
For a batch, the most similar approved segments above ``threshold`` are picked,
same novel first, then other novels.
"""

from __future__ import annotations

import hashlib
import logging
import math
import sqlite3
import sys
import time
from array import array
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

import httpx

from engine.config import DEFAULT_EXAMPLE_THRESHOLD, Settings
from engine.translator.ollama_client import OllamaClient, OllamaError
from engine.translator.segmenter import is_translatable

log = logging.getLogger(__name__)

# DEFAULT_EXAMPLE_THRESHOLD 0.75, measured with bge-m3 on 155 paragraphs of a novel:
# 99% of unrelated pairs score below 0.71; near-paraphrases score 0.85 and more.
MAX_EXAMPLES = 3
EMBED_BATCH = 16
MAX_VECTORS = 20_000  # above this, pure-Python search gets slow (ask before sqlite-vec)
MAX_EXAMPLE_CHARS = 600  # longer paragraphs make poor examples for a small context


def pack(vector: Sequence[float]) -> bytes:
    """L2-normalised float32 little-endian bytes."""
    norm = math.sqrt(math.sumprod(vector, vector)) or 1.0
    values = array("f", (x / norm for x in vector))
    if sys.byteorder != "little":
        values.byteswap()
    return values.tobytes()


def unpack(blob: bytes) -> array:
    values = array("f")
    values.frombytes(blob)
    if sys.byteorder != "little":
        values.byteswap()
    return values


def text_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


# --- embedding -------------------------------------------------------------------------


def _approved(join: str) -> str:
    """FROM/WHERE clause of approved, visible segments, with an extra ``join``."""
    return (
        f"FROM segments s JOIN chapters c ON c.id = s.chapter_id {join} "
        "WHERE s.status = 'approved' AND s.deleted_at IS NULL AND c.deleted_at IS NULL"
    )


def pending(
    conn: sqlite3.Connection, model: str, project_id: int | None = None
) -> list[tuple[int, str]]:
    """(segment id, source text) of approved segments needing a (new) vector."""
    sql = "SELECT s.id, s.source_text, e.model, e.text_hash " + _approved(
        "LEFT JOIN segment_embeddings e ON e.segment_id = s.id"
    )
    params: tuple = ()
    if project_id is not None:
        sql += " AND c.project_id = ?"
        params = (project_id,)
    return [
        (r["id"], r["source_text"])
        for r in conn.execute(sql + " ORDER BY s.id", params)
        if is_translatable(r["source_text"])
        and (r["model"] != model or r["text_hash"] != text_hash(r["source_text"]))
    ]


@dataclass(frozen=True)
class EmbedReport:
    embedded: int
    seconds: float

    @property
    def per_second(self) -> float:
        return self.embedded / self.seconds if self.seconds else 0.0


async def embed_pending(
    conn: sqlite3.Connection,
    client: OllamaClient,
    project_id: int | None = None,
    batch: int = EMBED_BATCH,
    on_progress: Callable[[int, int], None] | None = None,
) -> EmbedReport:
    """Embed every pending approved segment (of one project, or all), ``batch`` at
    a time, saving each batch as it arrives."""
    todo = pending(conn, client.model, project_id)
    started = time.perf_counter()
    for i in range(0, len(todo), batch):
        chunk = todo[i : i + batch]
        vectors = await client.embed([text for _, text in chunk])
        with conn:
            conn.executemany(
                "INSERT OR REPLACE INTO segment_embeddings "
                "(segment_id, model, dim, vector, text_hash) VALUES (?, ?, ?, ?, ?)",
                [
                    (sid, client.model, len(vec), pack(vec), text_hash(text))
                    for (sid, text), vec in zip(chunk, vectors, strict=True)
                ],
            )
        if on_progress:
            on_progress(i + len(chunk), len(todo))
    return EmbedReport(len(todo), time.perf_counter() - started)


# --- retrieval ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Example:
    segment_id: int
    project_id: int
    chapter_id: int
    source: str
    target: str  # the approved Arabic
    similarity: float


@dataclass(frozen=True)
class _Entry:
    segment_id: int
    project_id: int
    chapter_id: int
    source: str
    target: str
    vector: array


class ExampleIndex:
    """Approved, embedded segments of every novel, loaded once (e.g. per chapter run)."""

    def __init__(self, entries: Sequence[_Entry]):
        self.entries = list(entries)
        if len(self.entries) > MAX_VECTORS:
            log.warning(
                "%d vectors: pure-Python search is getting slow (consider sqlite-vec)",
                len(self.entries),
            )

    @classmethod
    def load(cls, conn: sqlite3.Connection, model: str) -> ExampleIndex:
        rows = conn.execute(
            "SELECT s.id, c.project_id, s.chapter_id, s.source_text, "
            "COALESCE(s.final_text, s.machine_text) AS target, e.vector, e.text_hash "
            + _approved("JOIN segment_embeddings e ON e.segment_id = s.id")
            + " AND e.model = ? ORDER BY s.id",
            (model,),
        ).fetchall()
        return cls(
            [
                _Entry(
                    r["id"],
                    r["project_id"],
                    r["chapter_id"],
                    r["source_text"],
                    r["target"],
                    unpack(r["vector"]),
                )
                for r in rows
                if r["target"]
                and len(r["source_text"]) <= MAX_EXAMPLE_CHARS
                and r["text_hash"] == text_hash(r["source_text"])
            ]
        )

    def __len__(self) -> int:
        return len(self.entries)

    def search(
        self,
        queries: Iterable[Sequence[float]],
        project_id: int,
        *,
        k: int = MAX_EXAMPLES,
        threshold: float = DEFAULT_EXAMPLE_THRESHOLD,
        exclude_segments: Iterable[int] = (),
        exclude_chapters: Iterable[int] = (),
    ) -> list[Example]:
        """Up to ``k`` examples with similarity ≥ ``threshold`` to any query vector:
        same novel first, then other novels, most similar first within each."""
        skip_segments, skip_chapters = set(exclude_segments), set(exclude_chapters)
        normalised = [unpack(pack(q)) for q in queries]
        best: dict[int, tuple[float, _Entry]] = {}
        for e in self.entries:
            if e.segment_id in skip_segments or e.chapter_id in skip_chapters:
                continue
            sim = max((math.sumprod(q, e.vector) for q in normalised), default=0.0)
            if sim >= threshold:
                best[e.segment_id] = (sim, e)
        ranked = sorted(best.values(), key=lambda x: (x[1].project_id != project_id, -x[0]))
        return [
            Example(e.segment_id, e.project_id, e.chapter_id, e.source, e.target, round(sim, 4))
            for sim, e in ranked[:k]
        ]


class ExampleFinder:
    """Examples for a batch's English paragraphs: embeds them (one request) and
    searches the index. Embedding errors never stop a translation: examples are
    then switched off for the rest of the run and the reason is kept in ``error``."""

    def __init__(
        self,
        client: OllamaClient,
        index: ExampleIndex,
        project_id: int,
        *,
        threshold: float = DEFAULT_EXAMPLE_THRESHOLD,
        k: int = MAX_EXAMPLES,
        exclude_chapters: Iterable[int] = (),
    ):
        self.client = client
        self.index = index
        self.project_id = project_id
        self.threshold = threshold
        self.k = k
        self.exclude_chapters = tuple(exclude_chapters)
        self.error: str | None = None

    async def __call__(
        self, texts: Sequence[str], exclude_segments: Iterable[int] = ()
    ) -> list[Example]:
        if not len(self.index) or self.error or not texts:
            return []
        try:
            vectors = await self.client.embed(list(texts))
        except OllamaError as exc:
            self.error = str(exc)
            log.warning("examples disabled for this run: %s", exc)
            return []
        return self.index.search(
            vectors,
            self.project_id,
            k=self.k,
            threshold=self.threshold,
            exclude_segments=exclude_segments,
            exclude_chapters=self.exclude_chapters,
        )


def embed_client(
    settings: Settings, transport: httpx.AsyncBaseTransport | None = None
) -> OllamaClient:
    """Client for the embedding model (``settings.embed_model``)."""
    return OllamaClient(
        base_url=settings.ollama_url, model=settings.embed_model, transport=transport
    )


def make_finder(
    conn: sqlite3.Connection,
    settings: Settings,
    project_id: int,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    exclude_chapters: Iterable[int] = (),
) -> ExampleFinder:
    """Example finder over every approved, embedded segment (loaded now)."""
    client = embed_client(settings, transport)
    return ExampleFinder(
        client,
        ExampleIndex.load(conn, client.model),
        project_id,
        threshold=settings.example_threshold,
        exclude_chapters=exclude_chapters,
    )
