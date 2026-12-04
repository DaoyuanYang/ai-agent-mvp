"""Local Markdown corpus loader.

v1 sources:
- `01_clients/*/outputs/客户全景文档.md` — customer-scoped overview docs
- `03_topics/**/*.md`, `reports/**/*.md` — team-level topics and reports
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

OVERVIEW_FILENAME = "客户全景文档.md"
MAX_FILE_BYTES = 800_000

_H1 = re.compile(r"^#\s+(.+)$", re.MULTILINE)


@dataclass(slots=True)
class LoadedDocument:
    source_type: str
    source_key: str
    title: str
    doc_type: str
    visibility: str
    content: str
    content_hash: str
    customer_name_raw: str | None = None
    doc_metadata: dict = field(default_factory=dict)


def _read(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _title(text: str, fallback: str) -> str:
    match = _H1.search(text)
    if match:
        return match.group(1).strip()[:200]
    return fallback[:200]


def _doc(
    path: Path,
    root: Path,
    *,
    doc_type: str,
    visibility: str,
    customer_name_raw: str | None = None,
) -> LoadedDocument | None:
    text = _read(path)
    if text is None or not text.strip():
        return None
    rel = path.relative_to(root).as_posix()
    return LoadedDocument(
        source_type="local_md",
        source_key=rel,
        title=_title(text, path.stem),
        doc_type=doc_type,
        visibility=visibility,
        content=text,
        content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        customer_name_raw=customer_name_raw,
        doc_metadata={"path": rel, "bytes": len(text.encode("utf-8"))},
    )


def load_local_corpus(
    root: str | Path,
    *,
    include_clients: bool = True,
    include_topics: bool = True,
) -> list[LoadedDocument]:
    root = Path(root).expanduser()
    docs: list[LoadedDocument] = []

    if include_clients:
        clients_dir = root / "01_clients"
        if clients_dir.is_dir():
            for overview in sorted(clients_dir.glob(f"*/outputs/{OVERVIEW_FILENAME}")):
                customer = overview.parent.parent.name
                doc = _doc(
                    overview,
                    root,
                    doc_type="customer_overview",
                    visibility="customer",
                    customer_name_raw=customer,
                )
                if doc:
                    docs.append(doc)

    if include_topics:
        for folder, doc_type in (("03_topics", "topic"), ("reports", "report")):
            base = root / folder
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*.md")):
                doc = _doc(path, root, doc_type=doc_type, visibility="team")
                if doc:
                    docs.append(doc)

    return docs
