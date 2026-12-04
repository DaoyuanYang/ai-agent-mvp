import os

import pytest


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
