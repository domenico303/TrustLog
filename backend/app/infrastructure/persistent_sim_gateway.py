"""One-process demo gateway. Keep its independent reference across container restarts."""
import json
import os
import threading
from pathlib import Path

from app.infrastructure.simulated import SimulatedAnchorGateway


class PersistentDemoGateway(SimulatedAnchorGateway):
    def __init__(self, path):
        super().__init__(confirmations_needed=1)
        self._lock = threading.RLock()
        self.path = Path(path)
        if self.path.exists():
            saved = json.loads(self.path.read_text())
            self._nonce = saved["nonce"]
            self.contract_state = {int(k): bytes.fromhex(v) for k, v in saved["blocks"].items()}
            self.txs = {k: dict(v, hash=bytes.fromhex(v["hash"])) for k, v in saved["txs"].items()}

    def _save(self):
        saved = {"nonce": self._nonce,
                 "blocks": {k: v.hex() for k, v in self.contract_state.items()},
                 "txs": {k: dict(v, hash=v["hash"].hex()) for k, v in self.txs.items()}}
        temp = self.path.with_suffix(".tmp")
        with temp.open("w") as stream:
            json.dump(saved, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, self.path)

    def prepare(self, block_id, block_hash):
        with self._lock:
            tx = super().prepare(block_id, block_hash)
            self._save()
            return tx

    def broadcast(self, attempt):
        with self._lock:
            result = super().broadcast(attempt)
            self._save()
            return result

    def status(self, tx_hash):
        with self._lock:
            pending = self.txs.get(tx_hash, {}).get("status") == "pending"
            status = super().status(tx_hash)
            if pending:
                self._save()
            return status
