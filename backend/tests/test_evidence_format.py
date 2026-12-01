import json


def canonical_bytes(value: object) -> bytes:
    text = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return text.encode("utf-8")


def test_login_payload_matches_reference_bytes():
    payload = {"action": "login"}
    expected = bytes.fromhex("7b22616374696f6e223a226c6f67696e227d")
    assert canonical_bytes(payload) == expected


def test_nested_keys_unicode_and_array_order():
    payload = {"z": [2, 1], "a": {"z": "città", "a": True}}
    expected = '{"a":{"a":true,"z":"città"},"z":[2,1]}'.encode("utf-8")
    assert canonical_bytes(payload) == expected
