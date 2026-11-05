"""Cross-language vectors for lotus/v1. Values were checked against PHP
(ksort + json_encode with JSON_UNESCAPED_SLASHES|JSON_UNESCAPED_UNICODE),
sha256sum and `openssl dgst -hmac`, so they are not just this code agreeing with itself."""

import hashlib
import hmac

import pytest

from lotus_pipeline.canonical import CanonicalError, canonical_json, changeset_sha256
from lotus_pipeline.signing import canonical_request, sign, signature_matches

OPS = [
    {
        "op": "set_setting",
        "key": "promo_lunch_note",
        "from": "Mon–Fri, 11am–2pm. Main plus drink.",
        "to": "Mon–Fri, 11:30am–2:30pm. Main plus drink.",
    },
    {"to": "https://chope.co/lotus", "from": "/book/", "op": "set_setting", "key": "cta_url"},
    {"op": "set_post_meta", "post_id": 7, "key": "lotus_meta_desc", "from": "", "to": "Lunch at Lotus Kitchen"},
]
CANONICAL = (
    '[{"from":"Mon–Fri, 11am–2pm. Main plus drink.","key":"promo_lunch_note","op":"set_setting",'
    '"to":"Mon–Fri, 11:30am–2:30pm. Main plus drink."},'
    '{"from":"/book/","key":"cta_url","op":"set_setting","to":"https://chope.co/lotus"},'
    '{"from":"","key":"lotus_meta_desc","op":"set_post_meta","post_id":7,"to":"Lunch at Lotus Kitchen"}]'
)
SHA256 = "5e3e322dc7d1db64f3bb68420356f2b1fd547eab7e8fa9208971525b59750541"


def test_canonical_json_sorts_keys_keeps_unicode_and_slashes():
    encoded = canonical_json(OPS)
    assert encoded == CANONICAL
    assert "\\u2013" not in encoded and "\\/" not in encoded
    assert encoded.encode("utf-8")[:12] == b'[{"from":"Mo'


def test_changeset_hash_vector():
    assert changeset_sha256(OPS) == SHA256
    assert hashlib.sha256(CANONICAL.encode("utf-8")).hexdigest() == SHA256


def test_nested_keys_are_sorted_and_arrays_keep_order():
    assert canonical_json({"b": [3, 1, {"z": 1, "a": 2}], "a": None}) == '{"a":null,"b":[3,1,{"a":2,"z":1}]}'


@pytest.mark.parametrize(
    "value",
    [
        [{"op": "set_setting", "to": 12.0}],
        [{"to": "line\nbreak"}],
        [{"to": "tab\there"}],
        [{"to": "line separator"}],
        [{"to": "para separator"}],
        [{"to": "del\x7f"}],
    ],
)
def test_values_the_two_encoders_disagree_on_are_rejected(value):
    with pytest.raises(CanonicalError):
        canonical_json(value)


def test_hmac_signing_vector_for_get():
    canonical = canonical_request("GET", "/lotus/v1/settings", 1762308000, "0123456789abcdef0123456789abcdef", b"")
    assert canonical == (
        "GET\n/lotus/v1/settings\n1762308000\n0123456789abcdef0123456789abcdef\n"
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )
    signature = sign("test-secret", "GET", "/lotus/v1/settings", 1762308000, "0123456789abcdef0123456789abcdef", b"")
    assert signature == "78019a44c9be29bfd633015baecb53ce5ad752bfff07e27afa1ef5564a698e28"


def test_hmac_signing_vector_for_post_body():
    body = b'{"cr_id":"cr_0123456789ab","ops":[]}'
    expected_canonical = (
        "POST\n/lotus/v1/changesets\n1762308000\n0123456789abcdef0123456789abcdef\n" + hashlib.sha256(body).hexdigest()
    )
    expected = hmac.new(b"test-secret", expected_canonical.encode(), hashlib.sha256).hexdigest()
    args = ("POST", "/lotus/v1/changesets", 1762308000, "0123456789abcdef0123456789abcdef", body)
    assert sign("test-secret", *args) == expected
    assert signature_matches("test-secret", *args, expected)
    assert not signature_matches("other-secret", *args, expected)
    assert not signature_matches("test-secret", "POST", "/lotus/v1/changesets", 1762308001, args[3], body, expected)
