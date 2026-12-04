"""OpenAI-compatible chat client (DeepSeek / Ollama / any compatible endpoint).

Only the two call shapes the agent needs are implemented: a blocking
`complete()` for structured preamble work and a streaming `stream()` used by
the chat SSE endpoint. Streaming yields `{"delta": str}` chunks and finishes
with a single `{"usage": LLMUsage}` item.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import structlog

from app.core.config import get_settings

log = structlog.get_logger(__name__)


class LLMError(RuntimeError):
    """Raised when the upstream model call fails or returns malformed data."""


@dataclass
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class LLMResult:
    content: str
    usage: LLMUsage


class ChatClient:
    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout_s: int | None = None,
        max_tokens: int | None = None,
    ) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.llm_base_url).rstrip("/")
        self.api_key = settings.llm_api_key if api_key is None else api_key
        self.model = model or settings.llm_model_default
        self.timeout_s = timeout_s or settings.llm_timeout_s
        self.max_tokens = max_tokens or settings.llm_max_tokens

    @property
    def display_name(self) -> str:
        return self.model

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _url(self) -> str:
        base = self.base_url
        if not base.endswith("/v1"):
            base = f"{base}/v1"
        return f"{base}/chat/completions"

    async def complete(
        self,
        messages: list[dict],
        *,
        max_tokens: int | None = None,
        temperature: float = 0.2,
    ) -> LLMResult:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens or self.max_tokens,
            "stream": False,
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                response = await client.post(self._url(), headers=self._headers(), json=payload)
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMError(f"chat completion failed: {exc}") from exc

        try:
            content = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("malformed chat completion payload") from exc
        usage = data.get("usage") or {}
        return LLMResult(
            content=content,
            usage=LLMUsage(
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
            ),
        )

    async def stream(
        self,
        messages: list[dict],
        *,
        max_tokens: int | None = None,
        temperature: float = 0.3,
    ) -> AsyncIterator[dict]:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens or self.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                async with client.stream(
                    "POST", self._url(), headers=self._headers(), json=payload
                ) as response:
                    if response.status_code >= 400:
                        body = (await response.aread()).decode("utf-8", "replace")[:500]
                        # Some providers reject stream_options; retry once without it.
                        if response.status_code == 400 and "stream_options" in body:
                            payload.pop("stream_options", None)
                        else:
                            raise LLMError(f"chat stream failed: HTTP {response.status_code} {body}")
                    else:
                        async for item in self._iter_sse(response):
                            yield item
                        return
                async with client.stream(
                    "POST", self._url(), headers=self._headers(), json=payload
                ) as retry:
                    if retry.status_code >= 400:
                        body = (await retry.aread()).decode("utf-8", "replace")[:500]
                        raise LLMError(f"chat stream failed: HTTP {retry.status_code} {body}")
                    async for item in self._iter_sse(retry):
                        yield item
        except httpx.HTTPError as exc:
            raise LLMError(f"chat stream failed: {exc}") from exc

    @staticmethod
    async def _iter_sse(response: httpx.Response) -> AsyncIterator[dict]:
        usage = LLMUsage()
        async for line in response.aiter_lines():
            line = line.strip()
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            raw_usage = chunk.get("usage")
            if raw_usage:
                usage = LLMUsage(
                    prompt_tokens=int(raw_usage.get("prompt_tokens") or 0),
                    completion_tokens=int(raw_usage.get("completion_tokens") or 0),
                )
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            reasoning = delta.get("reasoning") or delta.get("reasoning_content")
            if reasoning:
                yield {"reasoning": reasoning}
            content = delta.get("content")
            if content:
                yield {"delta": content}
        yield {"usage": usage}


class FakeChatClient(ChatClient):
    """Deterministic client for tests and offline demos."""

    def __init__(self, answer: str = "（离线示例回答）", *, fail: bool = False) -> None:
        self.base_url = "fake://"
        self.api_key = ""
        self.model = "fake-model"
        self.timeout_s = 5
        self.max_tokens = 512
        self.answer = answer
        self.fail = fail

    @property
    def display_name(self) -> str:
        return self.model

    async def complete(self, messages: list[dict], **_kwargs) -> LLMResult:
        if self.fail:
            raise LLMError("fake failure")
        return LLMResult(
            content=self.answer,
            usage=LLMUsage(prompt_tokens=len(str(messages)) // 2, completion_tokens=len(self.answer)),
        )

    async def stream(self, messages: list[dict], **_kwargs) -> AsyncIterator[dict]:
        if self.fail:
            raise LLMError("fake failure")
        text = self.answer
        for index in range(0, len(text), 8):
            yield {"delta": text[index : index + 8]}
        yield {"usage": LLMUsage(prompt_tokens=len(str(messages)) // 2, completion_tokens=len(text))}


def estimate_cost(usage: LLMUsage) -> float:
    settings = get_settings()
    return round(
        usage.prompt_tokens / 1_000_000 * settings.llm_price_input_cny_per_m
        + usage.completion_tokens / 1_000_000 * settings.llm_price_output_cny_per_m,
        6,
    )
