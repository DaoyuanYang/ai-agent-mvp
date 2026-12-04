"""Text helpers for the RAG pipeline: tokenization and normalization."""

from __future__ import annotations

import re
import unicodedata

import jieba

_WS = re.compile(r"\s+")
# Tokens made only of punctuation / symbols add nothing to tsquery.
_KEEP = re.compile(r"[\w一-鿿]+", re.UNICODE)

CUSTOMER_SUFFIXES = (
    "股份有限公司",
    "有限责任公司",
    "有限公司",
    "集团有限公司",
    "集团",
    "科技",
    "网络",
    "信息",
)


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("​", "").replace("﻿", "")
    return _WS.sub(" ", text).strip()


def tokenize(text: str) -> list[str]:
    """jieba search-mode tokens, lowercased, punctuation removed, order kept."""
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in jieba.lcut_for_search(normalize_text(text).lower()):
        token = raw.strip()
        if not token or not _KEEP.fullmatch(token):
            continue
        if token in seen:
            continue
        seen.add(token)
        tokens.append(token)
    return tokens


def token_text(text: str) -> str:
    return " ".join(tokenize(text))


def estimate_tokens(text: str) -> int:
    """Rough token estimate: CJK chars count ~1, latin words ~1 per 4 chars."""
    cjk = sum(1 for ch in text if "一" <= ch <= "鿿")
    other = len(text) - cjk
    return cjk + max(other // 4, 0)


def normalize_customer_name(name: str) -> str:
    name = normalize_text(name)
    for suffix in CUSTOMER_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix) + 1:
            name = name[: -len(suffix)]
            break
    return name.strip(" -_·")
