"""Read-only verification of V2 bundles, using the trusted public key alone."""
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.domain.audit_evidence import AuditEvidence


class EvidenceVerifier(AuditEvidence):
    def __init__(self, public_key: bytes):
        key = Ed25519PublicKey.from_public_bytes(public_key)

        def verify(message: bytes, signature: bytes) -> bool:
            try:
                key.verify(signature, message)
            except (InvalidSignature, TypeError, ValueError):
                return False
            return True

        super().__init__(verify)


def build_evidence_digest() -> EvidenceVerifier:
    path = os.environ.get("TRUSTLOG_TRUSTED_PUBLIC_KEY_FILE", "/run/secrets/trusted_public_key")
    raw = Path(path).read_bytes()
    if len(raw) != 32:
        encoded = raw.rstrip(b"\r\n")
        if len(encoded) != 64 or any(c not in b"0123456789abcdefABCDEF" for c in encoded):
            raise ValueError("expected 32 raw public key bytes or 64 hex digits")
        raw = bytes.fromhex(encoded.decode("ascii"))
    return EvidenceVerifier(raw)
