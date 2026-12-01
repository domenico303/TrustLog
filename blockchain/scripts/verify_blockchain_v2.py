#!/usr/bin/env python3
"""One-command cross-platform verifier for TrustLog Chain V2 (feature/blockchain).

Runs:
  1. Shared V2 contract checks (unittest)
  2. V1 + V2 offline gateway tests (pytest)
  3. Solidity TrustLogAnchor contract tests via Hardhat (npm test)
  4. Optional live read-only Sepolia verification (--sepolia-readonly, no private key needed)
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

DEFAULT_PUBLIC_SEPOLIA_RPC = "https://ethereum-sepolia-rpc.publicnode.com"
DEFAULT_TEST_CONTRACT = "0xf5b1E260B4ea3A9702f2AcE908f6666035a28038"


def _resolve_backend_python(repo_root: Path) -> str:
    candidates = [
        repo_root / "backend" / ".venv" / "bin" / "python",
        repo_root / "backend" / ".venv" / "Scripts" / "python.exe",
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return sys.executable


def _run_step(title: str, cmd: list[str], cwd: Path, env: dict[str, str]) -> None:
    print(f"\n=== {title} ===")
    print(f"$ {' '.join(cmd)}")
    completed = subprocess.run(cmd, cwd=str(cwd), env=env)
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run all TrustLog V2 blockchain checks automatically."
    )
    parser.add_argument(
        "--skip-solidity",
        action="store_true",
        help="Skip Hardhat Solidity tests in blockchain/.",
    )
    parser.add_argument(
        "--sepolia-readonly",
        action="store_true",
        help="Also run live read-only verification against Ethereum Sepolia (no private key required).",
    )
    parser.add_argument(
        "--rpc-url",
        default="",
        help="Optional Sepolia HTTPS RPC URL for --sepolia-readonly (defaults to env or public Sepolia RPC).",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    backend_dir = repo_root / "backend"
    blockchain_dir = repo_root / "blockchain"
    py = _resolve_backend_python(repo_root)

    base_env = os.environ.copy()

    _run_step(
        "1/3 Shared V2 contract checks",
        [py, "-m", "unittest", "discover", "-s", "tests", "-p", "test_v2_shared_contract.py", "-v"],
        cwd=backend_dir,
        env=base_env,
    )

    _run_step(
        "2/3 V1 + V2 blockchain gateway tests (offline)",
        [
            py,
            "-m",
            "pytest",
            "-ra",
            "tests/test_blockchain_gateway_contract.py",
            "tests/test_v2_gateway.py",
        ],
        cwd=backend_dir,
        env=base_env,
    )

    if not args.skip_solidity:
        npm_cmd = shutil.which("npm.cmd" if os.name == "nt" else "npm") or shutil.which("npm")
        if not npm_cmd:
            print("\n[ERROR] npm not found in PATH. Install Node.js or pass --skip-solidity.")
            return 1
        hh_env = base_env.copy()
        hh_env.setdefault("CI", "true")
        hh_env.setdefault("HARDHAT_DISABLE_TELEMETRY_PROMPT", "true")
        if not (blockchain_dir / "node_modules").exists():
            _run_step(
                "3a/3 Installing Hardhat dependencies in blockchain/",
                [npm_cmd, "install"],
                cwd=blockchain_dir,
                env=hh_env,
            )
        _run_step(
            "3/3 Solidity contract tests (Hardhat local node)",
            [npm_cmd, "test"],
            cwd=blockchain_dir,
            env=hh_env,
        )

    if args.sepolia_readonly:
        ro_env = base_env.copy()
        ro_env["TRUSTLOG_RUN_SEPOLIA_READONLY"] = "1"
        ro_env.setdefault("TRUSTLOG_CONTRACT_ADDRESS", DEFAULT_TEST_CONTRACT)
        if args.rpc_url.strip():
            ro_env["SEPOLIA_RPC_URL"] = args.rpc_url.strip()
        elif not ro_env.get("SEPOLIA_RPC_URL") and not ro_env.get("SEPOLIA_RPC_URL_FILE"):
            local_rpc_file = repo_root / "secrets" / "sepolia_rpc.txt"
            if local_rpc_file.exists() and local_rpc_file.read_text(encoding="utf-8").strip():
                ro_env["SEPOLIA_RPC_URL_FILE"] = str(local_rpc_file)
            else:
                ro_env["SEPOLIA_RPC_URL"] = DEFAULT_PUBLIC_SEPOLIA_RPC

        _run_step(
            "Bonus: Live read-only verification on Ethereum Sepolia (no private key)",
            [
                py,
                "-m",
                "pytest",
                "-ra",
                "tests/test_v2_gateway.py",
                "-k",
                "test_live_sepolia_readonly_verify_anchored_block",
            ],
            cwd=backend_dir,
            env=ro_env,
        )

    print("\nALL CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
