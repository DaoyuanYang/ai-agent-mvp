"""arq worker tasks: nightly incremental knowledge indexing.

Run with:  arq app.workers.settings.WorkerSettings
The worker needs Redis. Indexing is incremental (file hash), so a nightly run
only embeds new or changed chunks.
"""

from __future__ import annotations

import os

import structlog
from arq import cron
from arq.connections import RedisSettings

from app.core.config import get_settings
from app.db.session import dispose_engine, get_session_factory
from app.rag.embedder import Embedder
from app.rag.indexer import index_local_documents
from app.rag.loader import load_local_corpus

log = structlog.get_logger(__name__)


def _kb_root() -> str:
    return os.environ.get("KB_ROOT") or "~/Desktop/feishuCLI_claude/xinqidian"


async def index_knowledge(_ctx: dict) -> dict:
    docs = load_local_corpus(_kb_root())
    if not docs:
        log.warning("index_knowledge_empty_corpus", root=_kb_root())
        return {"documents": 0}
    embedder = Embedder()
    factory = get_session_factory()
    try:
        async with factory() as db:
            stats = await index_local_documents(db, docs, embedder=embedder, prune=True)
    finally:
        await dispose_engine()
    result = stats.as_dict()
    log.info("index_knowledge_done", **result)
    return result


class WorkerSettings:
    functions = [index_knowledge]
    cron_jobs = [cron(index_knowledge, hour=2, minute=17, run_at_startup=False)]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_tries = 3
    job_timeout = 1800
