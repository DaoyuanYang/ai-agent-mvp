"""Index the local Markdown corpus into agent.documents/chunks.

    uv run python -m scripts.index_knowledge --root ~/Desktop/feishuCLI_claude/xinqidian
    uv run python -m scripts.index_knowledge --clients-only --no-embed
"""

import argparse
import asyncio
import os

from app.db.session import dispose_engine, get_session_factory
from app.rag.embedder import Embedder
from app.rag.indexer import index_local_documents
from app.rag.loader import load_local_corpus

DEFAULT_ROOT = "~/Desktop/feishuCLI_claude/xinqidian"


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=os.environ.get("KB_ROOT") or DEFAULT_ROOT)
    parser.add_argument("--clients-only", action="store_true")
    parser.add_argument("--topics-only", action="store_true")
    parser.add_argument("--no-embed", action="store_true")
    parser.add_argument("--no-prune", action="store_true")
    args = parser.parse_args()

    docs = load_local_corpus(
        args.root,
        include_clients=not args.topics_only,
        include_topics=not args.clients_only,
    )
    if not docs:
        print(f"no markdown found under {args.root}")
        return 1
    print(f"loaded {len(docs)} documents from {args.root}")

    embedder = None if args.no_embed else Embedder()
    factory = get_session_factory()
    async with factory() as db:
        stats = await index_local_documents(
            db, docs, embedder=embedder, prune=not args.no_prune
        )
    await dispose_engine()

    print(
        "indexed={docsIndexed} skipped={docsSkipped} failed={docsFailed} "
        "chunks={chunksWritten} embedded={embedded} archived={archived}".format(
            **stats.as_dict()
        )
    )
    if stats.embedding_failed_docs:
        print(f"embedding failed for {stats.embedding_failed_docs} docs (keyword-only)")
    for error in stats.errors[:10]:
        print(f"  ! {error}")
    return 0 if stats.docs_failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
