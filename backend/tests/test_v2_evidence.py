import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from app.adapters.cryptography import v2
from app.application.ports.key_management import DecryptionError
from app.domain.v2 import EventV2, Issue

V = json.loads((Path(__file__).parent / "fixtures/v2_evidence_vectors.json").read_text(encoding="utf-8"))
CLOSED = datetime.fromisoformat("2026-11-30T09:05:00Z")
ZERO = bytes(32)


@pytest.fixture
def service():
    return v2.KeyStoreAdapter(*(bytes.fromhex(V[k]) for k in ("aes", "seed", "trusted")))


def event(vector):
    data = vector["event"].copy()
    data["timestamp"] = datetime.fromisoformat(data["timestamp"])
    return EventV2(**data)


@pytest.fixture
def records(service):
    result = []
    for i, vector in enumerate(V["records"]):
        with patch.object(v2.secrets, "token_bytes", return_value=bytes.fromhex(vector["nonce"])):
            result.append(service.seal(event(vector), "pam-demo", "v2-001", i))
    return tuple(result)


@pytest.mark.parametrize("i", [0, 1, 2])
def test_record_vector(i, service, records):
    r, vector = records[i], V["records"][i]
    assert v2.canonical(event(vector).payload).decode() == vector["plaintext"]
    assert v2.canonical(v2.aad(r)).decode() == vector["aad_text"]
    for field in ("nonce", "ciphertext", "tag", "digest"):
        assert getattr(r, field).hex() == vector[field]
    assert service.open_event(r) == event(vector)


@pytest.mark.parametrize("n", [1, 2, 3])
def test_block_vectors(n, service, records):
    block = service.close_block(1, ZERO, tuple(reversed(records[:n])), CLOSED)
    expected = V["blocks"][n - 1]
    assert block.records == records[:n]
    assert v2.header_bytes(block.header).decode() == expected["header_text"]
    assert block.header.merkle_root.hex() == expected["root"]
    assert block.block_hash.hex() == expected["block_hash"]
    assert block.signature.hex() == expected["signature"]
    assert service.verify_l1(block.records).ok
    assert service.verify_l2(block, ZERO).ok


def test_normal_nonce_and_port(service):
    e = event(V["records"][0])
    a, b = [service.seal(e, "pam-demo", "v2-001", 0) for _ in range(2)]
    assert a.nonce != b.nonce
    assert service.open_event(a) == service.open_event(b) == e
    assert service.decrypt(service.encrypt(b"V1")) == b"V1"


@pytest.mark.parametrize("field", ["ciphertext", "tag", "digest", "metadata", "admin_id", "action_type",
                                   "position", "source_id", "submission_id", "event_id", "timestamp"])
def test_l1_tamper(field, service, records):
    r = records[0]
    value = getattr(r, field)
    if isinstance(value, bytes):
        value = bytes([value[0] ^ 1]) + value[1:]
    elif field == "timestamp":
        value = CLOSED
    elif field == "position":
        value = 8
    elif field == "metadata":
        value = {"changed": True}
    else:
        value += "!"
    bad = replace(r, **{field: value})
    expected = {Issue("digest_mismatch", bad.position)}
    if field != "digest":
        expected.add(Issue("gcm_authentication", bad.position))
    assert set(service.verify_l1((bad,)).issues) == expected
    with pytest.raises(DecryptionError):
        service.open_event(bad)


def test_rewritten_digest(service, records):
    block = service.close_block(1, ZERO, records, CLOSED)
    changed = replace(records[0], ciphertext=b"x")
    changed = replace(changed, digest=v2.digest(changed))
    rewritten = replace(block, records=(changed, *records[1:]))
    assert service.verify_l1(rewritten.records).issues == (Issue("gcm_authentication", 0),)
    assert Issue("merkle_root") in service.verify_l2(rewritten, ZERO).issues


def test_shape(service, records):
    block = service.close_block(1, ZERO, records, CLOSED)
    for sequence, code in [(records[::-1], "record_order"), (records[:-1], "event_count"),
                           ((replace(records[0], source_id="other"), *records[1:]), "record_context")]:
        result = service.verify_l2(replace(block, records=sequence), ZERO)
        assert code in [issue.code for issue in result.issues]


def test_signatures(service, records):
    block = service.close_block(1, ZERO, records, CLOSED)
    for sig, code in [(b"", "missing_signature"), (bytes(64), "invalid_signature")]:
        assert Issue(code) in service.verify_l2(replace(block, signature=sig), ZERO).issues
    other = v2.KeyStoreAdapter(bytes(32), bytes(32), bytes.fromhex("11" * 32))
    assert Issue("invalid_signature") in other.verify_l2(block, ZERO).issues


def test_second_block(service, records):
    first = service.close_block(1, ZERO, records, CLOSED)
    next_record = service.seal(event(V["records"][0]), "pam-demo", "v2-002", 0)
    second = service.close_block(2, first.block_hash, (next_record,), CLOSED)
    assert service.verify_l2(second, first.block_hash).ok
    assert Issue("previous_hash") in service.verify_l2(second, ZERO).issues
    altered = replace(second, header=replace(second.header, prev_hash=ZERO))
    assert {i.code for i in service.verify_l2(altered, first.block_hash).issues} == {"previous_hash", "header_hash"}


def test_naive_timestamp(service):
    e = event(V["records"][0])
    with pytest.raises(ValueError):
        service.seal(replace(e, timestamp=e.timestamp.replace(tzinfo=None)), "s", "i", 0)
