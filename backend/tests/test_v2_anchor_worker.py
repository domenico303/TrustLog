"""V2 anchoring worker with an in-memory AnchorStore and a simulated gateway.

Covers: save_prepared before broadcast, reconciliation of the same tx_hash after a
restart, claims that do not increment attempts, fifth failure -> failed, expired
lease, publication blocked on altered data, mismatching on-chain hash, revert.

From backend/:  python -m pytest tests/test_v2_anchor_worker.py
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from app.adapters.api.v2_acquisition import SubmissionIn
from app.application.use_cases.v2_anchor_worker import AnchorWorker
from app.domain.v2 import StaleClaim
from tests.v2_support import fixture_body, make_harness


def seeded(confirmations=0):
    h = make_harness(confirmations=confirmations)
    body = SubmissionIn.model_validate(fixture_body(), strict=False).to_domain()
    assert h.components.acquisition.submit(body).created
    return h


def restart(h) -> AnchorWorker:
    """New worker process: same persistence and network, empty memory."""
    return AnchorWorker(h.db.blocks, h.db.anchors, h.evidence, h.gateway, clock=h.clock,
                        sleep=h.clock.advance)


def test_happy_path_confirms_and_opens_gate():
    h = seeded()
    assert h.worker.run_once() == "confirmed"
    job = h.db.state.jobs[1]
    assert job.status == "confirmed" and job.attempts == 0
    assert h.gateway.read_hash(1) == h.db.blocks.load(1).block_hash
    assert h.gateway.prepared == 1 and h.db.gate_open()
    assert h.worker.run_once() == "idle"


def test_confirmation_awaited_within_the_lease():
    h = seeded(confirmations=2)  # two confirmations, as on Sepolia
    start = h.clock()
    assert h.worker.run_once() == "confirmed"
    assert h.clock() - start < timedelta(seconds=45)  # waits within the lease only
    assert h.gateway.prepared == 1 and h.db.state.jobs[1].attempts == 0


def test_still_pending_after_lease_window_consumes_no_attempt():
    h = seeded(confirmations=1000)
    assert h.worker.run_once() == "pending"
    job = h.db.state.jobs[1]
    assert job.attempts == 0 and job.status == "pending" and not h.db.gate_open()
    assert h.worker.run_once() == "idle"  # lease of the first cycle still valid
    h.gateway.confirmations_needed = 0
    h.clock.advance(61)  # 60 s lease expired
    assert h.worker.run_once() == "confirmed"
    assert h.gateway.prepared == 1  # never a second transaction
    assert h.db.state.jobs[1].attempts == 0


def test_recover_does_not_block_waiting_for_confirmations():
    h = seeded(confirmations=1000)
    start = h.clock()
    assert h.components.console.recover("demo-admin") == "pending"
    assert h.clock() == start


def test_prepared_saved_before_broadcast_and_reused_after_restart():
    h = seeded()
    h.gateway.fail_broadcasts = 1  # failure at broadcast
    assert h.worker.run_once() == "retry"
    job = h.db.state.jobs[1]
    assert job.prepared is not None and job.attempts == 1
    tx_hash = job.prepared.tx_hash
    h.clock.advance(31)
    assert restart(h).run_once() == "confirmed"
    assert h.gateway.prepared == 1 and h.db.state.jobs[1].tx_hash == tx_hash


def test_crash_after_broadcast_before_outcome_reconciles_same_tx():
    h = seeded(confirmations=1)
    original_mark = h.db.anchors.mark_broadcast

    def crash(job, tx_hash):
        raise KeyboardInterrupt("worker stopped after the broadcast")
    h.db.anchors.mark_broadcast = crash
    with pytest.raises(KeyboardInterrupt):
        h.worker.run_once()
    h.db.anchors.mark_broadcast = original_mark
    assert h.gateway.broadcasts == 1 and h.db.state.jobs[1].prepared is not None
    h.clock.advance(61)  # the lease of the dead worker expires
    assert restart(h).run_once() == "confirmed"
    assert h.gateway.prepared == 1 and len(h.gateway.txs) == 1
    assert len(h.db.state.blocks) == 1  # no new block


def test_fifth_transient_failure_marks_failed_and_gate_stays_closed():
    h = seeded()
    h.gateway.fail_broadcasts = 10
    for attempt in range(1, 6):
        assert h.worker.run_once() == "retry"
        assert h.db.state.jobs[1].attempts == attempt
        h.clock.advance(31)
    assert h.db.state.jobs[1].status == "failed"
    assert h.worker.run_once() == "idle" and not h.db.gate_open()
    assert h.gateway.prepared == 1  # same bytes for every attempt


def test_retry_respects_30_second_spacing():
    h = seeded()
    h.gateway.fail_broadcasts = 1
    h.worker.run_once()
    h.clock.advance(29)
    assert h.worker.run_once() == "idle"
    h.clock.advance(2)
    assert h.worker.run_once() == "confirmed"


def test_tampered_record_blocks_publication():
    h = seeded()
    bundle = h.db.blocks.load(1)
    rec = bundle.records[0]
    h.db.tamper(1, replace(bundle, records=(replace(rec, tag=bytes(16)),) + bundle.records[1:]))
    assert h.worker.run_once() == "suspended"
    assert h.gateway.prepared == 0 and h.gateway.broadcasts == 0
    assert h.db.state.jobs[1].status == "suspended"
    assert "integrity:" in h.db.state.jobs[1].reason


def test_record_rewritten_with_updated_digest_is_caught_by_l2():
    h = seeded()
    from app.infrastructure.simulated import _aad, _digest
    bundle = h.db.blocks.load(1)
    rec = replace(bundle.records[0], metadata={"forged": True})
    rec = replace(rec, digest=_digest(_aad(rec), rec.nonce, rec.ciphertext, rec.tag))
    h.db.tamper(1, replace(bundle, records=(rec,) + bundle.records[1:]))
    report = h.components.console.verify.verify_block(1, "test")
    assert report.l2.ok is False and "merkle_root_mismatch" in report.l2.reason
    assert h.worker.run_once() == "suspended" and h.gateway.broadcasts == 0


def test_missing_signature_blocks_publication():
    h = seeded()
    h.db.tamper(1, replace(h.db.blocks.load(1), signature=b""))
    assert h.worker.run_once() == "suspended"
    assert "signature_missing" in h.db.state.jobs[1].reason


def test_onchain_hash_mismatch_suspends():
    h = seeded()
    h.gateway.contract_state[1] = b"\x11" * 32
    assert h.worker.run_once() == "suspended"
    assert h.db.state.jobs[1].reason == "onchain:hash_mismatch"
    assert h.gateway.broadcasts == 0


def test_reverted_transaction_suspends_without_new_publication():
    h = seeded()
    h.gateway.revert_next = True
    assert h.worker.run_once() == "suspended"
    assert h.db.state.jobs[1].reason == "tx:reverted" and h.gateway.prepared == 1


def test_lost_lease_is_detected():
    h = seeded(confirmations=1000)
    job = h.db.anchors.claim_due(h.clock())
    h.clock.advance(61)
    other = h.db.anchors.claim_due(h.clock())  # another worker takes the job
    assert other.lease_id != job.lease_id
    with pytest.raises(StaleClaim):
        h.db.anchors.save_prepared(job, h.gateway.prepare(1, job.block_hash))


def test_claim_does_not_increment_attempts():
    h = seeded(confirmations=1000)
    for _ in range(3):
        h.worker.run_once()
        h.clock.advance(61)
    assert h.db.state.jobs[1].attempts == 0


def test_recovery_from_console_runs_one_reconciliation_cycle():
    h = seeded()
    assert h.components.console.recover("demo-admin") == "confirmed"
    assert any(e.action == "recover" for e in h.components.audit.recent())
