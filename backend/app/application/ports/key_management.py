"""Contratto sincrono tra applicazione e adattatore crittografico."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class EncryptedRecord:
    nonce: bytes
    ciphertext: bytes
    tag: bytes


class DecryptionError(Exception):
    """Il record non può essere autenticato o decifrato."""


class KeyManagementPort(Protocol):
    def encrypt(self, data: bytes) -> EncryptedRecord:
        """Cifra i dati e restituisce nonce, testo cifrato e tag."""
        ...

    def decrypt(self, record: EncryptedRecord) -> bytes:
        """Restituisce i dati originali o solleva DecryptionError."""
        ...

    def sign(self, block_hash: bytes) -> bytes:
        """Firma l'hash di blocco di 32 byte."""
        ...

    def verify(self, block_hash: bytes, signature: bytes) -> bool:
        """Restituisce False se la firma non è valida per questo hash."""
        ...
