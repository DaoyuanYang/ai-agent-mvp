"""Heading-aware Markdown chunker.

Chunks target 400-800 tokens (Chinese chars ~ 1 token). Sections are split at
paragraph boundaries; oversized paragraphs fall back to sentence splitting.
Each chunk keeps its heading path so citations can point at a section.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from app.rag.text import estimate_tokens

MAX_TOKENS = 800
OVERLAP_TOKENS = 80
MIN_TOKENS = 24  # merge tiny sections into the previous chunk when possible

_HEADING_PREFIX = "#"


@dataclass(slots=True)
class Chunk:
    seq: int
    text: str
    section_path: str | None
    token_count: int


def _split_sentences(text: str) -> list[str]:
    """Split a long paragraph on Chinese/English sentence boundaries."""
    pieces: list[str] = []
    buffer = ""
    for ch in text:
        buffer += ch
        if ch in "。！？!?；;\n":
            if buffer.strip():
                pieces.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        pieces.append(buffer.strip())
    return pieces


def _split_long(text: str, max_tokens: int, overlap: int) -> list[str]:
    sentences = _split_sentences(text)
    if not sentences:
        return []
    out: list[str] = []
    current: list[str] = []
    current_tokens = 0
    for sentence in sentences:
        tokens = estimate_tokens(sentence)
        if current and current_tokens + tokens > max_tokens:
            out.append("".join(current).strip())
            tail: list[str] = []
            tail_tokens = 0
            for prev in reversed(current):
                prev_tokens = estimate_tokens(prev)
                if tail_tokens + prev_tokens > overlap:
                    break
                tail.insert(0, prev)
                tail_tokens += prev_tokens
            # Keep the overlap only if the next sentence still fits the bound.
            if tail_tokens + tokens > max_tokens:
                tail, tail_tokens = [], 0
            current = tail
            current_tokens = tail_tokens
        if tokens > max_tokens:
            # A single monster sentence: hard slice by characters.
            text_chars = list(sentence)
            step = max_tokens
            for start in range(0, len(text_chars), step - overlap):
                out.append("".join(text_chars[start : start + step]).strip())
            current, current_tokens = [], 0
            continue
        current.append(sentence)
        current_tokens += tokens
    if current:
        out.append("".join(current).strip())
    bounded: list[str] = []
    for piece in out:
        piece = piece.strip()
        if not piece:
            continue
        if estimate_tokens(piece) <= max_tokens:
            bounded.append(piece)
            continue
        chars = list(piece)
        for start in range(0, len(chars), max_tokens):
            bounded.append("".join(chars[start : start + max_tokens]).strip())
    return [piece for piece in bounded if piece]


def _sections(markdown: str) -> Iterable[tuple[str | None, str]]:
    """Yield (heading_path, body) sections in document order."""
    stack: list[tuple[int, str]] = []
    body: list[str] = []
    path: str | None = None

    def flush() -> tuple[str | None, str] | None:
        text = "\n".join(body).strip()
        return (path, text) if text else None

    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith(_HEADING_PREFIX):
            level = len(stripped) - len(stripped.lstrip("#"))
            title = stripped.lstrip("#").strip()
            if 1 <= level <= 6 and title:
                section = flush()
                if section:
                    yield section
                body = []
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, title))
                path = " / ".join(item[1] for item in stack)
                continue
        body.append(line)
    section = flush()
    if section:
        yield section


def chunk_markdown(
    markdown: str,
    *,
    max_tokens: int = MAX_TOKENS,
    overlap: int = OVERLAP_TOKENS,
) -> list[Chunk]:
    markdown = (
        unicodedata.normalize("NFKC", markdown)
        .replace("​", "")
        .replace("﻿", "")
    )
    if not markdown.strip():
        return []

    raw: list[tuple[str | None, str]] = []
    for path, body in _sections(markdown):
        body = body.strip()
        if not body:
            continue
        if estimate_tokens(body) <= max_tokens:
            raw.append((path, body))
            continue
        for piece in _split_long(body, max_tokens, overlap):
            raw.append((path, piece))

    # Merge consecutive tiny fragments that share a section path.
    merged: list[tuple[str | None, str]] = []
    for path, body in raw:
        if merged:
            prev_path, prev_body = merged[-1]
            if (
                path == prev_path
                and estimate_tokens(prev_body) < MIN_TOKENS
                and estimate_tokens(prev_body) + estimate_tokens(body) <= max_tokens
            ):
                merged[-1] = (prev_path, f"{prev_body}\n{body}")
                continue
        merged.append((path, body))

    chunks: list[Chunk] = []
    for seq, (path, body) in enumerate(merged):
        chunks.append(
            Chunk(seq=seq, text=body, section_path=path, token_count=estimate_tokens(body))
        )
    return chunks
