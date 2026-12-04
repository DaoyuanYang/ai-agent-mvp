"""Feishu (Lark) OAuth authorization-code client."""

from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from app.core.config import Settings, get_settings

AUTHORIZE_URL = "https://accounts.feishu.cn/open-apis/authen/v1/authorize"
TOKEN_URL = "https://open.feishu.cn/open-apis/authen/v2/oauth/token"
USERINFO_URL = "https://open.feishu.cn/open-apis/authen/v1/user_info"


class FeishuError(Exception):
    pass


@dataclass
class FeishuUser:
    open_id: str
    union_id: str | None
    name: str
    email: str | None
    avatar_url: str | None


class FeishuOAuth:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def configured(self) -> bool:
        return bool(self.settings.feishu_app_id and self.settings.feishu_app_secret)

    def authorize_url(self, state: str) -> str:
        query = urlencode(
            {
                "app_id": self.settings.feishu_app_id,
                "redirect_uri": self.settings.feishu_redirect_uri,
                "state": state,
                "scope": "contact:user.base:readonly",
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    async def exchange_code(self, code: str) -> str:
        body = {
            "grant_type": "authorization_code",
            "client_id": self.settings.feishu_app_id,
            "client_secret": self.settings.feishu_app_secret,
            "code": code,
            "redirect_uri": self.settings.feishu_redirect_uri,
        }
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(TOKEN_URL, json=body)
        data = _checked(resp)
        token = data.get("access_token")
        if not token:
            raise FeishuError("access_token missing in token response")
        return token

    async def get_user(self, access_token: str) -> FeishuUser:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"}
            )
        data = _checked(resp)
        payload = data.get("data") or data
        open_id = payload.get("open_id")
        name = payload.get("name") or payload.get("en_name")
        if not open_id or not name:
            raise FeishuError("open_id/name missing in user info")
        return FeishuUser(
            open_id=open_id,
            union_id=payload.get("union_id"),
            name=name,
            email=payload.get("email"),
            avatar_url=payload.get("avatar_url"),
        )


def _checked(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
    except ValueError as exc:
        raise FeishuError(f"non-JSON response ({resp.status_code})") from exc
    code = data.get("code")
    if resp.status_code >= 400 or (code not in (0, None)):
        raise FeishuError(f"feishu error {code}: {data.get('msg') or resp.text[:200]}")
    return data
