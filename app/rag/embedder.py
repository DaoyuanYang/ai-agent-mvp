"""Embedding client (OpenAI-compatible /embeddings, default local Ollama bge-m3)."""

from __future__ import annotations

import asyncio
import hashlib
import math

import httpx
import structlog

from app.core.config import get_settings

log = structlog.get_logger(__name__)

BATCH_SIZE = 16


class EmbeddingError(RuntimeError):
    pass


class Embedder:
    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        provider: str | None = None,
        dim: int | None = None,
        timeout: float = 60.0,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.embedding_base_url).rstrip("/")
        self.model = model or settings.embedding_model
        self.provider = (provider or settings.embedding_provider).lower()
        self.dim = dim or settings.embedding_dim
        self.timeout = timeout

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if self.provider == "fake":
            return [self._fake(text) for text in texts]

        out: list[list[float]] = []
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for start in range(0, len(texts), BATCH_SIZE):
                batch = texts[start : start + BATCH_SIZE]
                out.extend(await self._embed_batch(client, batch))
        return out

    async def embed_one(self, text: str) -> list[float]:
        vectors = await self.embed([text])
        if not vectors:
            raise EmbeddingError("empty embedding response")
        return vectors[0]

    async def _embed_batch(
        self, client: httpx.AsyncClient, batch: list[str]
    ) -> list[list[float]]:
        payload = {"model": self.model, "input": batch}
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                response = await client.post(f"{self.base_url}/embeddings", json=payload)
                response.raise_for_status()
                data = response.json().get("data") or []
                if len(data) != len(batch):
                    raise EmbeddingError(
                        f"expected {len(batch)} embeddings, got {len(data)}"
                    )
                vectors = [item["embedding"] for item in data]
                for vector in vectors:
                    if len(vector) != self.dim:
                        raise EmbeddingError(
                            f"embedding dim {len(vector)} != configured {self.dim}"
                        )
                return vectors
            except (httpx.HTTPError, KeyError, EmbeddingError) as exc:
                last_error = exc
                log.warning("embedding_batch_failed", attempt=attempt + 1, error=str(exc))
                await asyncio.sleep(0.5 * (attempt + 1))
        raise EmbeddingError(str(last_error))

    def _fake(self, text: str) -> list[float]:
        """Deterministic unit vector for tests (token bag hashed into dims)."""
        vector = [0.0] * self.dim
        for token in text.lower().split():
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] % 2 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]
