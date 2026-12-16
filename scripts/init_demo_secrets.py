from __future__ import annotations

import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def write_if_missing(path: Path, content: bytes, mode: int = 0o600) -> str:
    if path.exists():
        return f"SKIP (già presente): {path}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    try:
        os.chmod(path, mode)
    except OSError:
        pass
    return f"CREATED: {path}"


def main() -> int:
    root = Path.cwd()
    sec_dir = root / "secrets"
    ev_dir = sec_dir / "evidence"

    aes_path = ev_dir / "aes_key"
    seed_path = ev_dir / "signing_seed"
    pub_path = ev_dir / "trusted_public_key"
    db_pw_path = sec_dir / "db_password.txt"
    src_key_path = sec_dir / "source_api_key.txt"

    # Genera una coppia Ed25519 e una chiave AES-256 solo se servono file mancanti
    seed_bytes = (
        bytes.fromhex(seed_path.read_text(encoding="utf-8").strip())
        if seed_path.exists() and len(seed_path.read_text(encoding="utf-8").strip()) == 64
        else secrets.token_bytes(32)
    )
    priv_key = Ed25519PrivateKey.from_private_bytes(seed_bytes)
    pub_bytes = priv_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    aes_hex = (secrets.token_hex(32) + "\n").encode("ascii")

    results = [
        write_if_missing(db_pw_path, (secrets.token_urlsafe(24) + "\n").encode("utf-8")),
        write_if_missing(src_key_path, (secrets.token_urlsafe(24) + "\n").encode("utf-8")),
        write_if_missing(aes_path, aes_hex),
        write_if_missing(seed_path, (seed_bytes.hex() + "\n").encode("ascii")),
        write_if_missing(pub_path, (pub_bytes.hex() + "\n").encode("ascii")),
    ]

    for r in results:
        print(r)

    # Verifica finale dei file richiesti da compose.yaml e bootstrap.py
    expected = [db_pw_path, src_key_path, aes_path, seed_path, pub_path]
    missing = [str(p) for p in expected if not p.exists() or p.stat().st_size == 0]
    hex_checks = []
    for p in (aes_path, seed_path, pub_path):
        txt = p.read_text(encoding="utf-8").strip()
        ok_hex = len(txt) == 64 and all(c in "0123456789abcdefABCDEF" for c in txt)
        hex_checks.append((p.name, ok_hex))

    all_hex_ok = all(ok for _, ok in hex_checks)
    if not missing and all_hex_ok:
        print("ESITO ATTESO: OK - Tutti i segreti base sono presenti e formattati correttamente.")
        return 0

    print(f"ESITO ATTESO: FALLITO - missing={missing}, hex_checks={hex_checks}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
