import json

import pytest

from lotus_pipeline import approval
from lotus_pipeline.approval import ApprovalError, b64url_encode
from lotus_pipeline.state import Store

SECRET = "approval-secret-for-tests-0123456789"
CS, SHA = "cs_0123456789ab", "a" * 64
NOW = 1_800_000_000
TID, AUD = "lotus-kitchen", "lotus-kitchen"


def _mint(**overrides):
    args = {
        "tid": TID,
        "aud": AUD,
        "cs_id": CS,
        "cs_sha256": SHA,
        "sub": "owner",
        "now": NOW,
        "ttl_seconds": 600,
        "jti": "j1",
    } | overrides
    return approval.mint(SECRET, **args)


def _verify(token, **overrides):
    args = {"tid": TID, "aud": AUD, "cs_id": CS, "cs_sha256": SHA, "now": NOW} | overrides
    return approval.verify(token, SECRET, **args)


def test_round_trip_binds_changeset_and_hash():
    claims = _verify(_mint())
    assert (claims.tid, claims.aud) == (TID, AUD)
    assert (claims.cs, claims.cs_sha256, claims.sub, claims.exp, claims.jti) == (CS, SHA, "owner", NOW + 600, "j1")
    assert "=" not in _mint()  # base64url without padding


def test_tampered_claims_fail_signature():
    header, claims, signature = _mint().split(".")
    forged = json.loads(approval.b64url_decode(claims)) | {"cs": "cs_ffffffffffff"}
    token = ".".join([header, b64url_encode(json.dumps(forged).encode()), signature])
    with pytest.raises(ApprovalError, match="signature"):
        _verify(token, cs_id="cs_ffffffffffff")


@pytest.mark.parametrize("header", [{"alg": "none", "typ": "JWT"}, {"alg": "HS512", "typ": "JWT"}, {"alg": "HS256"}])
def test_other_algorithms_are_rejected(header):
    _, claims, signature = _mint().split(".")
    token = ".".join([b64url_encode(json.dumps(header).encode()), claims, signature if header["alg"] != "none" else ""])
    with pytest.raises(ApprovalError, match="HS256"):
        _verify(token)


def test_expired_token_is_rejected():
    token = _mint()
    _verify(token, now=NOW + 599)
    with pytest.raises(ApprovalError, match="expired"):
        _verify(token, now=NOW + 600)


def test_token_for_other_changeset_or_hash_is_rejected():
    with pytest.raises(ApprovalError, match="another changeset"):
        _verify(_mint(), cs_id="cs_bbbbbbbbbbbb")
    with pytest.raises(ApprovalError, match="hash"):
        _verify(_mint(), cs_sha256="b" * 64)


def test_wrong_secret_and_garbage_are_rejected():
    with pytest.raises(ApprovalError):
        approval.verify(_mint(), "another-secret-0123456789abcdef", tid=TID, aud=AUD, cs_id=CS, cs_sha256=SHA, now=NOW)
    for garbage in ("", "a.b", "a.b.c.d", "!!.@@.##", "eyJhbGciOiJIUzI1NiJ9.e30="):
        with pytest.raises(ApprovalError):
            _verify(garbage)


def test_token_for_other_tenant_or_site_is_rejected():
    with pytest.raises(ApprovalError, match="another tenant"):
        _verify(_mint(), tid="pho-sho")
    with pytest.raises(ApprovalError, match="another site"):
        _verify(_mint(), aud="pho-sho")


def test_token_without_tenant_or_site_claims_is_rejected():
    header, claims, _ = _mint().split(".")
    for claim in ("tid", "aud"):
        stripped = json.loads(approval.b64url_decode(claims))
        del stripped[claim]
        body = b64url_encode(json.dumps(stripped).encode())
        token = f"{header}.{body}.{b64url_encode(approval._mac(SECRET, f'{header}.{body}'))}"
        with pytest.raises(ApprovalError, match="tid, aud"):
            _verify(token)


def test_jti_can_be_consumed_once():
    store = Store().for_tenant(TID)
    claims = _verify(_mint())
    assert store.consume_approval(claims.jti, claims.exp, NOW)
    assert not store.consume_approval(claims.jti, claims.exp, NOW + 1)
