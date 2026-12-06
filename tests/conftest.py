import os

import pytest


@pytest.fixture
def alias_lookup():
    """Return an async helper that maps a customer name to its API alias."""

    async def _lookup(name: str, scope=None) -> str:
        from app.db.session import get_session_factory
        from app.services.masking import build_masker

        factory = get_session_factory()
        async with factory() as db:
            masker = await build_masker(db, scope)
            alias = masker.alias(name)
            assert alias is not None, f"customer not in masker: {name}"
            return alias

    return _lookup


@pytest.fixture(scope="session")
def snapshot_dir() -> str:
    default = os.path.expanduser(
        "~/Desktop/feishuCLI_claude/xinqidian/03_topics/customer-ai-quota/"
        "snapshots/2026-07-17/customer_ai_dashboard_20260717"
    )
    path = os.environ.get("XQ_SNAPSHOT_DIR", default)
    if not os.path.isdir(path):
        pytest.skip(f"snapshot not found: {path}")
    return path
