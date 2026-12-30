"""AES-GCM and Ed25519 primitives plus the original V2 compatibility facade."""
import secrets

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.application.ports.key_management import DecryptionError, EncryptedRecord, KeyManagementPort
from app.domain.evidence import BlockEvidence, aad, canonical, digest, header_bytes, instant, root


class CryptographyKeys(KeyManagementPort):
    def __init__(self, aes_key: bytes, signing_seed: bytes, trusted_public_key: bytes):
        if len(aes_key) != 32:
            raise ValueError("AES-256 requires 32 bytes")
        self._aes = AESGCM(aes_key)
        self._signer = Ed25519PrivateKey.from_private_bytes(signing_seed)
        self._trusted = Ed25519PublicKey.from_public_bytes(trusted_public_key)

    def encrypt(self, data: bytes, *, associated_data: bytes = b"") -> EncryptedRecord:
        nonce = secrets.token_bytes(12)
        sealed = self._aes.encrypt(nonce, data, associated_data)
        return EncryptedRecord(nonce, sealed[:-16], sealed[-16:])

    def decrypt(self, record: EncryptedRecord, *, associated_data: bytes = b"") -> bytes:
        if len(record.nonce) != 12 or len(record.tag) != 16:
            raise DecryptionError("invalid nonce or tag length")
        try:
            return self._aes.decrypt(record.nonce, record.ciphertext + record.tag, associated_data)
        except InvalidTag as exc:
            raise DecryptionError("GCM authentication failed") from exc

    def sign(self, block_hash: bytes) -> bytes:
        if len(block_hash) != 32:
            raise ValueError("expected 32-byte block hash")
        return self._signer.sign(block_hash)

    def verify(self, block_hash: bytes, signature: bytes) -> bool:
        if len(block_hash) != 32 or not signature:
            return False
        try:
            self._trusted.verify(signature, block_hash)
        except InvalidSignature:
            return False
        return True


class KeyStoreAdapter(CryptographyKeys, BlockEvidence):
    """KeyManagementPort adapter. Inherited evidence methods support legacy V2 callers."""

    def __init__(self, aes_key: bytes, signing_seed: bytes, trusted_public_key: bytes):
        CryptographyKeys.__init__(self, aes_key, signing_seed, trusted_public_key)
        BlockEvidence.__init__(self, self)
