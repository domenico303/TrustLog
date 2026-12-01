"""Controllo di import e di scambio, eseguibile prima dei quattro adapter."""
from datetime import datetime
import json
from pathlib import Path
import unittest

from app.application.ports.v2 import (
    AcquisitionTx, AdminStore, AnchorGateway, AnchorStore, BlockStore, EvidenceService,
)
from app.domain.v2 import CheckResult, EventV2, Issue, ReceiptV2, SubmissionV2


class SharedContractTest(unittest.TestCase):
    def test_common_submission(self):
        raw = json.loads((Path(__file__).parent / "fixtures/v2_contract_submission.json").read_text())
        events = []
        for item in raw["events"]:
            item["timestamp"] = datetime.fromisoformat(item["timestamp"])
            events.append(EventV2(**item))
        submission = SubmissionV2(raw["source_id"], raw["submission_id"], tuple(events))
        self.assertEqual([e.event_id for e in submission.events], ["e1", "e2"])
        self.assertEqual(ReceiptV2(submission.source_id, submission.submission_id,
                                   len(events), 1, "pending").event_count, 2)

    def test_verification_report(self):
        self.assertTrue(CheckResult().ok)
        self.assertFalse(CheckResult((Issue("digest_mismatch", 0),)).ok)

    def test_ports_available(self):
        for port, method in [(AcquisitionTx, "insert"), (AdminStore, "by_login"),
                             (AnchorGateway, "prepare"), (AnchorStore, "confirm"),
                             (BlockStore, "acquisition"), (EvidenceService, "seal")]:
            self.assertTrue(callable(getattr(port, method)))
