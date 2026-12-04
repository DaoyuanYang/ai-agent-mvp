import uuid

import pytest

from app.core.security import TokenError, create_access_token, create_state_token, decode_token


def test_access_token_roundtrip():
    uid = uuid.uuid4()
    token = create_access_token(uid, "manager", 3)
    payload = decode_token(token)
    assert payload["sub"] == str(uid)
    assert payload["role"] == "manager"
    assert payload["sv"] == 3


def test_state_token_type_is_enforced():
    state = create_state_token()
    with pytest.raises(TokenError):
        decode_token(state)  # access expected, state presented
    assert decode_token(state, expected_type="oauth_state")["nonce"]


def test_tampered_token_rejected():
    token = create_access_token(uuid.uuid4(), "member", 1)
    with pytest.raises(TokenError):
        decode_token(token + "x")
