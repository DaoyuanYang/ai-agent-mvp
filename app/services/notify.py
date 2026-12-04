"""Outbound notifications (Feishu bot webhook).

Disabled by default: with no `FEISHU_WEBHOOK_URL` the call is recorded as
`skipped`, which keeps local/dev runs side-effect free. Only approval-gated
report delivery ever calls this.
"""

from __future__ import annotations

import httpx
import structlog

from app.core.config import get_settings

log = structlog.get_logger(__name__)


async def send_feishu_text(text: str) -> tuple[bool, str]:
    settings = get_settings()
    url = settings.feishu_webhook_url
    if not url:
        return False, "disabled"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(url, json={"msg_type": "text", "content": {"text": text}})
            response.raise_for_status()
        return True, "sent"
    except httpx.HTTPError as exc:
        log.warning("feishu_notify_failed", error=str(exc))
        return False, f"error: {exc}"
