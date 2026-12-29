"""Semantic vector store over ChromaDB with an in-memory word-overlap fallback."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import chromadb
from chromadb.config import Settings
from chromadb.utils import embedding_functions
from loguru import logger

from pai.config.models.memory import VectorStoreConfig, VectorStoreProvider
from pai.memory.utils import _matches_where
from pai_trace.tracer import get_tracer

MAX_THREADS = 8  # blocking Chroma calls at the same time


def _where_names_a_user(where: dict[str, Any] | None) -> bool:
    """Whether a Chroma ``where`` filter constrains ``user_id`` (directly or inside ``$and``)."""
    if not where:
        return False
    if "user_id" in where:
        return where["user_id"] is not None
    return any(_where_names_a_user(part) for part in where.get("$and", []) if isinstance(part, dict))


def _new_threads() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=MAX_THREADS, thread_name_prefix="vector-store")


class VectorStore:
    """
    Semantic vector retrieval infrastructure.

    Does not decide what constitutes a memory — only indexes and retrieves
    text. Backend is ChromaDB if available, in-memory word-overlap fallback
    otherwise.
    """

    def __init__(
        self,
        persistence_path: str,
        collection_name: str,
        embedding_model: str,
    ) -> None:
        self.persistence_path = persistence_path
        self.collection_name = collection_name
        self.embedding_model = embedding_model

        self.client: Any = None  # chromadb client once connected
        self.collection: Any = None
        self.embed_fn: Any = None

        self._fallback_documents: list[dict[str, Any]] = []
        self._embed_lock = asyncio.Lock()
        self._threads = _new_threads()

    async def _in_thread[T](self, call: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
        """Run a blocking Chroma call. In threads of our own, so ``shutdown`` can wait for a call whose caller gave up."""
        run = functools.partial(contextvars.copy_context().run, call, *args, **kwargs)
        return await asyncio.get_running_loop().run_in_executor(self._threads, run)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self) -> None:
        tracer = get_tracer()
        async with tracer.span(
            "vector_store.initialize",
            collection=self.collection_name,
            persistence_path=self.persistence_path,
            embedding_model=self.embedding_model,
        ) as span:
            t0 = time.perf_counter()

            try:
                self.client = chromadb.PersistentClient(
                    path=self.persistence_path,
                    settings=Settings(anonymized_telemetry=False),
                )

                # No embedding model here: loading it (torch + weights) takes tens of seconds and
                # is only needed to embed text. count/get/delete work without it, so it is loaded
                # on the first add_document()/search() (see _ensure_embedder).
                self.collection = self.client.get_or_create_collection(
                    name=self.collection_name,
                    embedding_function=None,
                )

                elapsed_ms = (time.perf_counter() - t0) * 1000
                span.set_attribute("backend", "chroma")
                span.set_attribute(
                    "initialized_ms",
                    round(elapsed_ms, 1),
                )
                span.set_attribute(
                    "document_count",
                    self.collection.count() if hasattr(self.collection, "count") else None,
                )

                logger.info(
                    "VectorStore initialized: {} ({} docs, {:.0f}ms)",
                    self.collection_name,
                    self.collection.count() if hasattr(self.collection, "count") else "?",
                    elapsed_ms,
                )

            except Exception as exc:  # noqa: BLE001 - boundary: logged or fallback returned
                # Graceful degradation — do NOT propagate. This is a
                # supported fallback, not a failure.
                self.client = None
                self.collection = None
                self.embed_fn = None

                span.set_attribute("backend", "fallback")
                span.set_attribute(
                    "fallback_reason",
                    str(exc)[:500],
                )

                logger.warning(
                    "VectorStore unavailable; using in-memory fallback: {}",
                    exc,
                )

        # ------------------------------------------------------------------

    # Lazy embedding model
    # ------------------------------------------------------------------

    def _load_embedder(self) -> None:
        """Blocking: build the embedding function and rebind the collection to it."""
        embedding_fn_class = getattr(
            embedding_functions,
            "SentenceTransformerEmbeddingFunction",
            None,
        )
        if embedding_fn_class:
            # Prefer the local HuggingFace cache: no network round-trips on a start. Download
            # only the first time, when the model is not cached yet.
            try:
                fn = embedding_fn_class(
                    model_name=self.embedding_model,
                    local_files_only=True,
                )
            except Exception as exc:  # noqa: BLE001 - boundary: logged or fallback returned
                logger.info(
                    "Embedding model {} not cached locally ({}); downloading",
                    self.embedding_model,
                    type(exc).__name__,
                )
                fn = embedding_fn_class(model_name=self.embedding_model)
        else:
            fn = embedding_functions.DefaultEmbeddingFunction()
        self.collection = self.client.get_or_create_collection(
            name=self.collection_name,
            embedding_function=fn,
        )
        self.embed_fn = fn

    async def warm(self) -> None:
        """Load the embedding model now, in the background, so the first search does not wait for it. Never raises."""
        t0 = time.perf_counter()
        try:
            await self._ensure_embedder()
            logger.info("Embedding model warm-up finished ({:.0f}ms)", (time.perf_counter() - t0) * 1000)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - boundary: logged or fallback returned
            logger.warning("Embedding model warm-up failed (it will load on first use): {}", exc)

    async def _ensure_embedder(self) -> None:
        """Load the embedding model once, off the event loop, on first use."""
        if self.embed_fn is not None or self.client is None:
            return
        async with self._embed_lock:
            if self.embed_fn is not None:
                return
            t0 = time.perf_counter()
            await asyncio.to_thread(self._load_embedder)
            logger.info(
                "Embedding model {} loaded on first use ({:.0f}ms)",
                self.embedding_model,
                (time.perf_counter() - t0) * 1000,
            )

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Vectors of ``texts`` from the memory embedding model, for a caller that keeps them itself.

        Raises ``RuntimeError`` when there is no embedding model (the store runs on its word-overlap fallback)."""
        await self._ensure_embedder()
        if self.embed_fn is None:
            raise RuntimeError("no embedding model")
        vectors = await self._in_thread(self.embed_fn, list(texts))
        return [list(v) for v in vectors]

    # ------------------------------------------------------------------
    # Batch delete
    # ------------------------------------------------------------------

    async def delete_many(self, ids: list[str], *, strict: bool = False) -> int:
        """
        ``strict``: raise ``RuntimeError`` when the backend refuses, instead of reporting 0 deleted
        (a caller that must know the data is gone).

        Delete documents by id. Returns the number of ids attempted
        (Chroma doesn't return a count, so we report the input size).

        Callers that need the actual deleted count should subtract
        `count()` before/after. This is fine for the sweep use case,
        where every candidate id came from a fresh `search` call.
        """
        if not ids:
            return 0

        tracer = get_tracer()
        async with tracer.span(
            "vector_store.delete_many",
            id_count=len(ids),
            backend=("chroma" if self.collection is not None else "fallback"),
        ) as span:
            if self.collection is not None:
                try:
                    await self._in_thread(
                        self.collection.delete,
                        ids=list(ids),
                    )
                    span.set_attribute("deleted", len(ids))
                    return len(ids)
                except Exception as exc:
                    span.set_error(f"{type(exc).__name__}: {exc}")
                    if strict:
                        raise RuntimeError(f"vector store delete failed: {exc}") from exc
                    return 0

            # Fallback path
            before = len(self._fallback_documents)
            id_set = set(ids)
            self._fallback_documents = [d for d in self._fallback_documents if d["id"] not in id_set]
            removed = before - len(self._fallback_documents)
            span.set_attribute("deleted", removed)
            return removed

    async def delete_by_metadata(
        self,
        where: dict[str, Any],
        *,
        strict: bool = False,
    ) -> int:
        """
        ``strict``: as in ``delete_many``.

        Delete documents matching a metadata filter.

        Uses Chroma's native `where` support when available (O(1) scan
        on the backend); falls back to a Python filter over the in-memory
        corpus otherwise.

        Returns the number of documents removed. Chroma doesn't report
        counts, so on the Chroma path we measure the delta in `count()`
        before/after — accurate but incurs one extra round-trip. If you
        don't need the count, use `delete_by_metadata_count=None`…
        actually just use this; the extra count() is cheap.

        Use `delete_many(ids)` instead when you already have a precise
        list of ids — it's a single backend call with no count overhead.
        """
        if not where:
            return 0

        tracer = get_tracer()
        async with tracer.span(
            "vector_store.delete_by_metadata",
            where_keys=sorted(where.keys()),
            backend=("chroma" if self.collection is not None else "fallback"),
        ) as span:
            if self.collection is not None:
                try:
                    before = self.collection.count()
                    await self._in_thread(
                        self.collection.delete,
                        where=where,
                    )
                    after = self.collection.count()
                    removed = int(max(0, before - after))
                    span.set_attribute("deleted", removed)
                    return removed
                except Exception as exc:
                    span.set_error(f"{type(exc).__name__}: {exc}")
                    if strict:
                        raise RuntimeError(f"vector store delete failed: {exc}") from exc
                    return 0

            # Fallback path — evaluate where-clause in Python
            before = len(self._fallback_documents)
            self._fallback_documents = [
                d
                for d in self._fallback_documents
                if not _matches_where(
                    d.get("metadata") or {},
                    where,
                )
            ]
            removed = before - len(self._fallback_documents)
            span.set_attribute("deleted", removed)
            return removed

    # ------------------------------------------------------------------
    # Read helpers (non-semantic)
    # ------------------------------------------------------------------

    async def get_by_metadata(
        self,
        where: dict[str, Any],
        limit: int = 100,
        *,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """
        Fetch documents by metadata filter without running a semantic
        search. Used for maintenance tasks (sweeps, audits, exports)
        where the query is a filter, not a natural-language string.

        Returned shape matches `search`: {id, text, metadata, distance}
        with `distance` always None.
        """
        tracer = get_tracer()
        async with tracer.span(
            "vector_store.get_by_metadata",
            where_keys=sorted(where.keys()),
            limit=limit,
            backend=("chroma" if self.collection is not None else "fallback"),
        ) as span:
            if self.collection is not None:
                try:
                    results = await self._in_thread(
                        self.collection.get,
                        where=where or None,
                        limit=limit,
                        offset=offset,
                        include=["documents", "metadatas"],
                    )
                except Exception as exc:  # noqa: BLE001 - boundary: logged or fallback returned
                    span.set_error(f"{type(exc).__name__}: {exc}")
                    return []

                documents = results.get("documents") or []
                metadatas = results.get("metadatas") or []
                ids = results.get("ids") or []

                out = [
                    {
                        "id": ids[i],
                        "text": documents[i],
                        "metadata": metadatas[i] or {},
                        "distance": None,
                    }
                    for i in range(len(ids))
                ]
                span.set_attribute("result_count", len(out))
                return out

            # Fallback path
            filtered = [d for d in self._fallback_documents if _matches_where(d.get("metadata") or {}, where)]
            page = filtered[offset : offset + limit]
            out = [{**d, "distance": None} for d in page]
            span.set_attribute("result_count", len(out))
            return out

    async def count(
        self,
        *,
        where: dict[str, Any] | None = None,
    ) -> int:
        """Number of documents (optionally filtered by `where`)."""
        if self.collection is not None:
            try:
                if where:
                    # Chroma's count() doesn't accept where in older
                    # versions. Get with a large limit and count.
                    results = await self._in_thread(
                        self.collection.get,
                        where=where,
                        include=[],
                    )
                    return len(results.get("ids") or [])
                return await self._in_thread(self.collection.count)
            except Exception as exc:  # noqa: BLE001 - boundary: logged or fallback returned
                logger.warning("vector_store.count failed: {}", exc)
                return 0
        if where:
            return sum(1 for d in self._fallback_documents if _matches_where(d.get("metadata") or {}, where))
        return len(self._fallback_documents)

    async def clear(self) -> int:
        """
        Delete every document. Used in tests and after a schema change
        when old entries are known to be invalid.

        Returns the number of documents removed.
        """
        removed = await self.count()
        if self.collection is not None:
            try:
                await self._in_thread(self.collection.delete, ids=None)
                logger.info("VectorStore.clear: removed {} doc(s)", removed)
                return removed
            except Exception as exc:  # noqa: BLE001 - boundary: logged or fallback returned
                logger.warning("VectorStore.clear failed: {}", exc)
                return 0
        self._fallback_documents.clear()
        logger.info("VectorStore.clear: removed {} doc(s)", removed)
        return removed

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    async def add_document(
        self,
        text: str,
        metadata: dict[str, Any] | None = None,
        *,
        document_id: str | None = None,
    ) -> str:
        if not text:
            raise ValueError("Document text cannot be empty")

        document_id = document_id or str(uuid.uuid4())
        metadata = metadata or {}

        tracer = get_tracer()
        async with tracer.span(
            "vector_store.add_document",
            document_id=document_id,
            text_length=len(text),
            backend=("chroma" if self.collection is not None else "fallback"),
        ) as span:
            t0 = time.perf_counter()

            if self.collection is None:
                self._fallback_documents = [d for d in self._fallback_documents if d["id"] != document_id]
                self._fallback_documents.append(
                    {
                        "id": document_id,
                        "text": text,
                        "metadata": metadata,
                    }
                )
                span.set_attribute(
                    "fallback_size",
                    len(self._fallback_documents),
                )
                return document_id

            try:
                await self._ensure_embedder()
                await self._in_thread(
                    self.collection.upsert,  # `add` silently keeps the OLD text of an id that exists (ISS-0462)
                    documents=[text],
                    metadatas=[metadata],
                    ids=[document_id],
                )
                span.set_attribute(
                    "duration_ms",
                    round((time.perf_counter() - t0) * 1000, 1),
                )
                return document_id
            except Exception as exc:
                span.set_error(f"{type(exc).__name__}: {exc}")
                raise

    async def add_documents(
        self,
        texts: list[str],
        metadatas: list[dict[str, Any]],
        ids: list[str],
    ) -> int:
        """Add many documents with ONE embedding batch (document indexing). Existing ids are replaced."""
        if not texts:
            return 0
        if not (len(texts) == len(metadatas) == len(ids)):
            raise ValueError("texts, metadatas and ids must have the same length")
        if self.collection is None:
            for t, m, i in zip(texts, metadatas, ids, strict=False):
                self._fallback_documents = [d for d in self._fallback_documents if d["id"] != i]
                self._fallback_documents.append({"id": i, "text": t, "metadata": m})
            return len(texts)
        await self._ensure_embedder()
        await self._in_thread(self.collection.upsert, documents=texts, metadatas=metadatas, ids=ids)
        return len(texts)

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    async def search(
        self,
        query: str,
        limit: int = 5,
        *,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if not query:
            return []
        if not _where_names_a_user(where):
            raise ValueError("a vector search must be scoped to one user: pass where={'user_id': ...}")

        tracer = get_tracer()
        async with tracer.span(
            "vector_store.search",
            query_length=len(query),
            limit=limit,
            has_where=bool(where),
            backend=("chroma" if self.collection is not None else "fallback"),
        ) as span:
            if self.collection is None:
                fallback_results = self._fallback_search(
                    query,
                    limit,
                    where=where,
                )
                span.set_attribute("result_count", len(fallback_results))
                span.set_attribute(
                    "fallback_corpus_size",
                    len(self._fallback_documents),
                )
                return fallback_results

            # Clamp n_results to the live index size — Chroma warns (and
            # internally clamps) when you over-ask, but only after a
            # round-trip. Do it ourselves so the warning never fires and
            # the trace shows the effective limit.
            try:
                index_size = await self._in_thread(self.collection.count)
            except Exception:  # noqa: BLE001 - boundary: logged or fallback returned
                index_size = None

            if index_size == 0:
                # Nothing indexed: no result is possible, so don't load the embedding model.
                span.set_attribute("result_count", 0)
                return []

            effective_limit = limit
            if index_size is not None and index_size > 0:
                effective_limit = min(limit, index_size)
            if effective_limit != limit:
                span.set_attribute("clamped_limit", effective_limit)
            if effective_limit <= 0:
                span.set_attribute("result_count", 0)
                return []

            t0 = time.perf_counter()
            try:
                await self._ensure_embedder()
                results = await self._in_thread(
                    self.collection.query,
                    query_texts=[query],
                    n_results=effective_limit,
                    where=where,
                )
            except Exception as exc:  # noqa: BLE001 - boundary: logged or fallback returned
                span.set_error(f"{type(exc).__name__}: {exc}")
                return []

            duration_ms = (time.perf_counter() - t0) * 1000
            span.set_attribute("duration_ms", round(duration_ms, 1))

            documents = results.get("documents") or [[]]
            metadatas = results.get("metadatas") or [[]]
            ids = results.get("ids") or [[]]
            distances = results.get("distances") or [[]]

            output = []
            for index, document in enumerate(documents[0]):
                distance = None
                if distances and distances[0]:
                    distance = distances[0][index]
                output.append(
                    {
                        "id": ids[0][index],
                        "text": document,
                        "metadata": metadatas[0][index],
                        "distance": distance,
                    }
                )

            span.set_attribute("result_count", len(output))
            if output and output[0].get("distance") is not None:
                span.set_attribute(
                    "top_distance",
                    round(output[0]["distance"], 3),
                )

            return output

    def _fallback_search(
        self,
        query: str,
        limit: int,
        *,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        # Intentionally NOT traced — called from `search` which already
        # has a span.
        query_words = set(query.lower().split())
        scored = []
        for document in self._fallback_documents:
            if where and not _matches_where(
                document.get("metadata") or {},
                where,
            ):
                continue
            words = set(document["text"].lower().split())
            score = len(query_words & words)
            scored.append((score, document))

        scored.sort(key=lambda item: item[0], reverse=True)

        return [document for score, document in scored[:limit] if score > 0]

    # ------------------------------------------------------------------
    # Delete / shutdown
    # ------------------------------------------------------------------

    async def delete(self, document_id: str) -> None:
        tracer = get_tracer()
        async with tracer.span(
            "vector_store.delete",
            document_id=document_id,
        ) as span:
            if self.collection is not None:
                try:
                    await self._in_thread(
                        self.collection.delete,
                        ids=[document_id],
                    )
                    span.set_attribute("deleted", True)
                except Exception as exc:
                    span.set_error(f"{type(exc).__name__}: {exc}")
                    raise
            else:
                before = len(self._fallback_documents)
                self._fallback_documents = [d for d in self._fallback_documents if d["id"] != document_id]
                span.set_attribute(
                    "deleted",
                    len(self._fallback_documents) < before,
                )

    async def shutdown(self) -> None:
        client, self.client = self.client, None
        self.collection = None
        self.embed_fn = None
        # Closing the database under a running call crashes the whole process (ISS-0426), and a call goes on in its
        # thread when the request that made it is cancelled.
        threads, self._threads = self._threads, _new_threads()
        await asyncio.to_thread(threads.shutdown, cancel_futures=True)
        if client is not None:
            # chromadb keeps a shared "system" (sqlite handle + worker threads) alive until it
            # is stopped explicitly: dropping our reference is not enough.
            try:
                system = getattr(client, "_system", None)
                if system is not None:
                    await asyncio.to_thread(system.stop)
                from chromadb.api.shared_system_client import SharedSystemClient

                SharedSystemClient.clear_system_cache()
            except Exception as exc:  # noqa: BLE001 - boundary: logged or fallback returned
                logger.warning("VectorStore: chroma did not release cleanly: {}", exc)
        logger.info("VectorStore shutdown")


def create_vector_store(
    config: VectorStoreConfig,
) -> VectorStore:
    """
    Create a VectorStore instance based on the provided configuration.

    Args:
        config (VectorStoreConfig): The configuration for the vector store.

    Returns:
        VectorStore: An instance of the VectorStore class.
    """
    if config.backend == VectorStoreProvider.CHROMA:
        return VectorStore(
            persistence_path=config.persist_directory,
            collection_name=config.collection_name,
            embedding_model=config.embeddings.model_name,
        )
    else:
        raise ValueError(f"Unsupported vector store backend: {config.backend}")
