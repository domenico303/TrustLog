"""Regression checks for the production core and its composition boundaries."""
import ast
import json
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from app.application.use_cases.manage_system import ManageSystemUseCase, WorkerUnavailable
from app.application.use_cases.v2_acquisition import SubmitSubmissionV2
from app.application.use_cases.v3_reports import ReportConsultationService
from app.domain.v2 import Admin, EventV2, SubmissionV2

HERE = Path(__file__).resolve().parent
ADMIN = Admin(1, "operator", "unused", True)


class HexagonalAlignment(unittest.TestCase):
    def test_core_imports(self):
        for layer in ("domain", "application"):
            for path in (HERE.parent / "app" / layer).rglob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8-sig"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom):
                        names = [node.module or ""]
                    elif isinstance(node, ast.Import):
                        names = [alias.name for alias in node.names]
                    else:
                        continue
                    for name in names:
                        self.assertFalse(name.startswith(("app.adapters", "app.infrastructure",
                                                          "fastapi", "psycopg", "web3", "cryptography")), path)
                        if layer == "domain":
                            self.assertFalse(name.startswith("app.application"), path)

    def test_management(self):
        reader, queue, trail = Mock(), Mock(return_value=True), Mock()
        service = ManageSystemUseCase(reader, queue, trail)
        for actor in (None, replace(ADMIN, active=False)):
            with self.assertRaises(PermissionError):
                service.dashboard(actor)
            with self.assertRaises(PermissionError):
                service.recover(actor, 7)
        reader.assert_not_called()
        queue.assert_not_called()
        self.assertIs(service.dashboard(ADMIN), reader.return_value)
        self.assertTrue(service.recover(ADMIN, 7))
        queue.assert_called_once_with(7)
        trail.record.assert_called_once_with("operator", "request_recovery", "7", "queued")
        with self.assertRaises(WorkerUnavailable):
            ManageSystemUseCase(reader, None, trail).recover(ADMIN, 7)

    def test_report_service(self):
        store = Mock()
        store.recent.return_value = ([], 0)
        blocks = Mock(return_value=([{"block_id": 1, "tx_hash": "0x12"}], 1))
        service = ReportConsultationService(store, blocks, rate_provider=lambda: {"rate": 12})
        with self.assertRaises(PermissionError):
            service.list_blocks(None)
        blocks.assert_not_called()
        data = service.list_blocks(ADMIN)
        self.assertEqual(data["eth_eur"]["rate"], 12)
        self.assertEqual(data["items"][0]["explorer_url"], "https://sepolia.etherscan.io/tx/0x12")

    def test_acquisition_preserves_original_vectors(self):
        from app.adapters.cryptography.v2 import CryptographyKeys, KeyStoreAdapter
        from app.adapters.cryptography.v3_evidence import EvidenceVerifier
        from app.domain.evidence import BlockEvidence

        vectors = json.loads((HERE / "fixtures/v2_evidence_vectors.json").read_text(encoding="utf-8"))
        keys = [bytes.fromhex(vectors[k]) for k in ("aes", "seed", "trusted")]
        verifier = EvidenceVerifier(keys[2])
        for service in (BlockEvidence(CryptographyKeys(*keys)), KeyStoreAdapter(*keys)):
            for n, expected in enumerate(vectors["blocks"], 1):
                events, nonces = [], []
                for item in vectors["records"][:n]:
                    data = item["event"].copy()
                    data["timestamp"] = datetime.fromisoformat(data["timestamp"])
                    events.append(EventV2(**data))
                    nonces.append(bytes.fromhex(item["nonce"]))
                store = Mock()
                from contextlib import nullcontext
                tx = Mock()
                tx.find.return_value = None
                tx.reserve_next.return_value = (1, bytes(32))
                store.acquisition.return_value = nullcontext(tx)
                submit = SubmitSubmissionV2(store, service, lambda: datetime.fromisoformat("2026-11-30T09:05:00Z"))
                with patch("app.adapters.cryptography.v2.secrets.token_bytes", side_effect=nonces):
                    submit.submit(SubmissionV2("pam-demo", "v2-001", tuple(events)))
                bundle = tx.insert.call_args.args[0]
                self.assertEqual(bundle.block_hash.hex(), expected["block_hash"])
                self.assertEqual(bundle.signature.hex(), expected["signature"])
                self.assertTrue(service.verify_l2(bundle, bytes(32)).ok)
                self.assertEqual(service.open_event(bundle.records[0]), events[0])
                self.assertTrue(verifier.check_records(bundle).ok)
                self.assertTrue(verifier.check_structure(bundle, bytes(32)).ok)
                self.assertEqual(verifier.rebuilt_hash(bundle), bundle.block_hash)
                self.assertFalse(verifier.check_structure(replace(bundle, signature=b""), bytes(32)).ok)

    def test_dashboard_and_recovery_http(self):
        from types import SimpleNamespace
        from fastapi.testclient import TestClient
        from app.adapters.api.v2_admin import csrf_for
        from app.application.ports.v3 import CycleBusy
        from app.infrastructure.bootstrap import Container
        from app.main import create_app

        actor = Mock(resolve=lambda token: ADMIN if token == "demo" else None)
        v2 = SimpleNamespace(auth=actor, worker_loop=None, worker=None, audit=Mock(),
                             cookies=SimpleNamespace(secure=False))
        app = create_app(container_factory=lambda: Container(None, lambda: None, v2))
        reader = Mock(return_value={"acquisition_open": True})
        app.state.dashboard_summary = reader
        path = "/api/v3/admin/blocks/7/recover"
        headers = {"x-csrf-token": csrf_for("demo")}
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/v3/admin/dashboard").status_code, 401)
            reader.assert_not_called()
            client.cookies.set("trustlog_session", "demo")
            self.assertEqual(client.get("/api/v3/admin/dashboard").json(), reader.return_value)
            self.assertEqual(client.post(path).status_code, 403)
            self.assertEqual(client.post(path, headers=headers).status_code, 503)
            queue = Mock(side_effect=[True, False, CycleBusy()])
            app.state.management = ManageSystemUseCase(reader, queue, v2.audit)
            for status in (202, 409, 409):
                self.assertEqual(client.post(path, headers=headers).status_code, status)

    def test_report_and_rate_http(self):
        from fastapi.testclient import TestClient
        from app.adapters.api.v3_reports import InMemoryReportStore, create_reports_test_app
        from app.adapters.exchange_rates import CachedEthEurRateProvider

        store = InMemoryReportStore([{"report_id": "saved", "checked_at": "2026-12-01"}])
        app = create_reports_test_app(store, lambda **kwargs: ([], 0), resolve_admin=lambda req: ADMIN)
        with TestClient(app) as client:
            api = "/api/v3/admin/reports"
            self.assertEqual(client.get(api).json()["total"], 1)
            self.assertEqual(client.get(api + "/saved").json()["report_id"], "saved")
            self.assertEqual(client.get(api + "/absent").status_code, 404)
        provider = CachedEthEurRateProvider(fetchers=(("offline", Mock(side_effect=OSError())),))
        self.assertEqual(provider()["source"], "fallback")
