import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from app.adapters.cryptography import v2
from app.adapters.cryptography.v3_evidence import EvidenceVerifier, build_evidence_digest
from app.domain.v2 import BlockBundle, BlockHeader, EncryptedEvent, Issue

V = json.loads((Path(__file__).parent / "fixtures/v2_evidence_vectors.json").read_text(encoding="utf-8"))
ZERO = bytes(32)


def vector(n):
    rows = []
    for item in V["records"][:n]:
        context = item["aad"].copy()
        del context["version"]
        context["timestamp"] = datetime.fromisoformat(context["timestamp"])
        binary = {k: bytes.fromhex(item[k]) for k in ("nonce", "ciphertext", "tag", "digest")}
        rows.append(EncryptedEvent(**context, **binary))
    block = V["blocks"][n - 1]
    h = json.loads(block["header_text"])
    h.update(closed_at=datetime.fromisoformat(h["closed_at"]), prev_hash=bytes.fromhex(h["prev_hash"]),
             merkle_root=bytes.fromhex(h["merkle_root"]))
    return BlockBundle(tuple(rows), BlockHeader(**h), bytes.fromhex(block["block_hash"]),
                       bytes.fromhex(block["signature"]))


@pytest.fixture
def verifier(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("audit attempted a private-key operation")
    for operation in ("sign", "decrypt", "open_event"):
        monkeypatch.setattr(v2.KeyStoreAdapter, operation, forbidden)
    return EvidenceVerifier(bytes.fromhex(V["trusted"]))


@pytest.mark.parametrize("n", [1, 2, 3])
def test_v2_vectors(verifier, n):
    b = vector(n)
    assert verifier.check_records(b).ok and verifier.check_structure(b, ZERO).ok
    assert verifier.rebuilt_hash(b) == b.block_hash
    assert verifier.rebuilt_hash(replace(b, block_hash=b"x" * 32)) == b.block_hash


def test_rewrite(verifier):
    b = vector(3)
    r = replace(b.records[1], ciphertext=b"changed")
    bad = replace(b, records=(b.records[0], r, b.records[2]))
    assert verifier.check_records(bad).issues == (Issue("digest_mismatch", 1),)
    rewritten = replace(bad, records=(b.records[0], replace(r, digest=v2.digest(r)), b.records[2]))
    assert verifier.check_records(rewritten).ok
    assert Issue("merkle_root") in verifier.check_structure(rewritten, ZERO).issues
    assert Issue("invalid_signature") in verifier.check_structure(rewritten, ZERO).issues
    assert verifier.rebuilt_hash(rewritten) == verifier.rebuilt_hash(bad) != b.block_hash
    fake_root = v2.root(rewritten.records)
    forged = replace(rewritten, header=replace(b.header, merkle_root=fake_root),
                     block_hash=verifier.rebuilt_hash(rewritten))
    assert Issue("invalid_signature") in verifier.check_structure(forged, ZERO).issues


def test_shape_and_link(verifier):
    b = vector(3)
    assert Issue("event_count") in verifier.check_structure(replace(b, records=b.records[:-1]), ZERO).issues
    assert Issue("record_order", 0) in verifier.check_structure(replace(b, records=b.records[::-1]), ZERO).issues
    assert Issue("previous_hash") in verifier.check_structure(b, bytes([1])*32).issues


@pytest.mark.parametrize(("sig", "code"), [(b"", "missing_signature"), (bytes(64), "invalid_signature")])
def test_signature(verifier, sig, code):
    assert Issue(code) in verifier.check_structure(replace(vector(1), signature=sig), ZERO).issues


@pytest.mark.parametrize("hex_file", [False, True])
def test_factory(tmp_path, monkeypatch, hex_file):
    path = tmp_path / "trusted"
    path.write_bytes(V["trusted"].encode() + b"\r\n" if hex_file else bytes.fromhex(V["trusted"]))
    monkeypatch.setenv("TRUSTLOG_TRUSTED_PUBLIC_KEY_FILE", str(path))
    assert build_evidence_digest().check_structure(vector(2), ZERO).ok
    path.write_bytes(b"bad")
    with pytest.raises(ValueError):
        build_evidence_digest()
