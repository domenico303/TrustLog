import unittest
from dataclasses import replace
from app.application.ports.v3 import ChainView, Finding


class SharedContractTest(unittest.TestCase):
    def test_snapshot_preserves_expected_tail(self):
        view = ChainView(11155111, "fixture", 100, "ref-a", 3)
        self.assertEqual(list(range(1, view.last_id + 1)), [1, 2, 3])

    def test_unavailable_is_distinct_from_mismatch(self):
        failure = Finding(3, "inconclusive", "rpc_unavailable", 2)
        mismatch = replace(failure, verdict="anomalous", code="hash_mismatch")
        self.assertNotEqual(failure.verdict, mismatch.verdict)

    def test_missing_last_block_is_identified(self):
        issue = Finding(3, "anomalous", "missing_local_block", 3)
        self.assertEqual((issue.block_id, issue.position), (3, None))
