from __future__ import annotations

from datetime import UTC, datetime, timedelta
from web3 import Web3

from app.adapters.blockchain.sepolia import SEPOLIA_CHAIN_ID, SepoliaAnchorGateway
from app.application.ports.blockchain_gateway import AnchorConflictError, AnchorStatus
from app.application.use_cases.v2_acquisition import SubmitSubmissionV2
from app.application.use_cases.v2_anchor_worker import AnchorWorker
from app.domain.v2 import EventV2, SubmissionV2
from app.infrastructure.simulated import InMemoryPersistence, SimulatedEvidenceService
from tests.test_v2_gateway import (
    TEST_CONTRACT_ADDRESS,
    TEST_PRIVATE_KEY,
    SimulatedSepoliaProvider,
    make_gateway,
)


class _MutableClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> datetime:
        self.now = self.now + timedelta(seconds=seconds)
        return self.now


def _seed_block_1(
    clock: _MutableClock,
) -> tuple[InMemoryPersistence, SimulatedEvidenceService, bytes]:
    db = InMemoryPersistence(clock=clock)
    evidence = SimulatedEvidenceService()
    submit = SubmitSubmissionV2(db.blocks, evidence, clock=clock)
    submission = SubmissionV2(
        source_id="pam-demo",
        submission_id="v3-rec-001",
        events=(
            EventV2(
                event_id="e1",
                timestamp=datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC),
                admin_id="ext-17",
                action_type="login",
                payload={"action": "login"},
                metadata={},
            ),
            EventV2(
                event_id="e2",
                timestamp=datetime(2026, 12, 1, 9, 1, 0, tzinfo=UTC),
                admin_id="ext-17",
                action_type="logout",
                payload={"action": "logout"},
                metadata={},
            ),
        ),
    )
    receipt = submit.submit(submission).receipt
    assert receipt.block_id == 1
    assert receipt.anchor_status == "pending"
    assert db.gate_open() is False
    bundle = db.blocks.load(1)
    return db, evidence, bundle.block_hash


def _make_worker(
    db: InMemoryPersistence,
    evidence: SimulatedEvidenceService,
    gateway: SepoliaAnchorGateway,
    clock: _MutableClock,
) -> AnchorWorker:
    return AnchorWorker(
        db.blocks,
        db.anchors,
        evidence,
        gateway,
        clock=clock,
        sleep=lambda _seconds: None,
    )


def test_lost_receipt_after_broadcast_reconciles_same_tx() -> None:
    clock = _MutableClock(datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC))
    db, evidence, block_hash = _seed_block_1(clock)
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider, required_confirmations=2)
    worker = _make_worker(db, evidence, gateway, clock)

    # Broadcast succeeds on the node, then the receipt lookup times out (lost response).
    provider.fail_next_receipt_with = TimeoutError("receipt RPC timed out")
    assert worker.run_once(wait_for_confirmation=False) == "retry"

    saved_job = db.state.jobs[1]
    assert saved_job.prepared is not None
    assert saved_job.attempts == 1
    assert db.gate_open() is False
    original_tx_hash = saved_job.prepared.tx_hash
    assert len(provider.broadcast_calls) == 1

    # Meanwhile the original tx is mined and gets 2 confirmations.
    provider.mine_tx(original_tx_hash, succeed=True)
    provider.advance_blocks(1)

    # After 30s retry delay, a fresh worker reconciles the SAME tx without republishing.
    clock.advance(30)
    restarted_worker = _make_worker(
        db, evidence, make_gateway(provider, required_confirmations=2), clock
    )
    assert restarted_worker.run_once(wait_for_confirmation=False) == "confirmed"
    assert db.gate_open() is True
    assert db.state.jobs[1].tx_hash == original_tx_hash
    assert len(provider.broadcast_calls) == 1
    assert provider.last_anchored_id == 1
    assert provider.hashes[1] == block_hash


def test_restart_after_prepare_reuses_signed_bytes_without_second_nonce() -> None:
    clock = _MutableClock(datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC))
    db, evidence, block_hash = _seed_block_1(clock)
    provider = SimulatedSepoliaProvider()

    # Worker 1 prepares and saves PreparedTx, then fails before broadcast reaches the node.
    provider.fail_next_send_with = ConnectionError("connection reset before node accepted tx")
    worker1 = _make_worker(db, evidence, make_gateway(provider), clock)
    assert worker1.run_once(wait_for_confirmation=False) == "retry"

    prepared = db.state.jobs[1].prepared
    assert prepared is not None
    assert prepared.nonce == 0
    assert len(provider.mempool) == 0
    assert db.gate_open() is False

    # After restart, Worker 2 must rebroadcast the exact same raw_tx (same nonce and tx_hash).
    clock.advance(30)
    worker2 = _make_worker(db, evidence, make_gateway(provider), clock)
    assert worker2.run_once(wait_for_confirmation=False) == "pending"
    assert len(provider.mempool) == 1
    assert prepared.tx_hash in provider.mempool
    assert provider.broadcast_calls[-1] == prepared.raw_tx

    provider.mine_tx(prepared.tx_hash, succeed=True)
    provider.advance_blocks(1)

    clock.advance(61)  # lease expires -> due again for confirmation check
    assert worker2.run_once(wait_for_confirmation=False) == "confirmed"
    assert db.gate_open() is True
    assert provider.last_anchored_id == 1
    assert provider.hashes[1] == block_hash
    assert provider.nonces[gateway_sender()] == 1


def gateway_sender() -> str:
    return Web3.to_checksum_address(
        make_gateway(SimulatedSepoliaProvider(), private_key=TEST_PRIVATE_KEY).wallet_address
    ).lower()


def test_pending_transaction_respects_two_confirmation_depth_without_consuming_attempt() -> None:
    clock = _MutableClock(datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC))
    db, evidence, block_hash = _seed_block_1(clock)
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider, required_confirmations=2)
    worker = _make_worker(db, evidence, gateway, clock)

    assert worker.run_once(wait_for_confirmation=False) == "pending"
    tx_hash = db.state.jobs[1].tx_hash
    assert tx_hash is not None
    assert db.state.jobs[1].attempts == 0
    assert db.gate_open() is False

    # Mined in inclusion block only (1 confirmation < 2): must remain pending, 0 attempts consumed.
    provider.mine_tx(tx_hash, succeed=True)
    assert gateway.status(tx_hash) == AnchorStatus.PENDING

    clock.advance(61)
    assert worker.run_once(wait_for_confirmation=False) == "pending"
    assert db.state.jobs[1].attempts == 0
    assert db.gate_open() is False

    # One successor block reaches depth 2 -> confirmed and gate reopens.
    provider.advance_blocks(1)
    assert gateway.status(tx_hash) == AnchorStatus.CONFIRMED

    clock.advance(61)
    assert worker.run_once(wait_for_confirmation=False) == "confirmed"
    assert db.gate_open() is True
    assert db.state.jobs[1].attempts == 0
    assert gateway.read_hash(1) == block_hash


def test_existing_onchain_same_hash_reconciles_and_without_prepared_suspends_safely() -> None:
    # Case A: prepared attempt exists and tx is already confirmed on-chain with identical hash.
    clock = _MutableClock(datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC))
    db, evidence, block_hash = _seed_block_1(clock)
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider, required_confirmations=2)

    attempt = gateway.prepare(1, block_hash)
    tx_hash = gateway.broadcast(attempt)
    provider.mine_tx(tx_hash, succeed=True)
    provider.advance_blocks(1)
    db.state.jobs[1].prepared = attempt

    worker = _make_worker(db, evidence, gateway, clock)
    assert worker.run_once(wait_for_confirmation=False) == "confirmed"
    assert db.gate_open() is True
    assert len(provider.broadcast_calls) == 1

    # Case B: identical hash already on-chain without any recorded attempt -> worker suspends
    # without publishing a duplicate tx, while gateway.reconcile recognizes the match.
    clock2 = _MutableClock(datetime(2026, 12, 3, 11, 0, 0, tzinfo=UTC))
    db2, evidence2, block_hash2 = _seed_block_1(clock2)
    provider2 = SimulatedSepoliaProvider()
    provider2.hashes[1] = block_hash2
    provider2.last_anchored_id = 1
    gateway2 = make_gateway(provider2, required_confirmations=2)

    worker2 = _make_worker(db2, evidence2, gateway2, clock2)
    assert worker2.run_once(wait_for_confirmation=False) == "suspended"
    assert db2.state.jobs[1].reason == "onchain:anchored_without_recorded_attempt"
    assert db2.gate_open() is False
    assert len(provider2.broadcast_calls) == 0

    rec = gateway2.reconcile(1, block_hash2, None)
    assert rec.action == "confirmed"
    assert rec.status == AnchorStatus.CONFIRMED
    assert len(provider2.broadcast_calls) == 0


def test_existing_onchain_different_hash_suspends_and_keeps_gate_closed() -> None:
    clock = _MutableClock(datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC))
    db, evidence, block_hash = _seed_block_1(clock)
    provider = SimulatedSepoliaProvider()
    conflicting_hash = b"\x99" * 32
    assert conflicting_hash != block_hash
    provider.hashes[1] = conflicting_hash
    provider.last_anchored_id = 1

    gateway = make_gateway(provider, required_confirmations=2)
    worker = _make_worker(db, evidence, gateway, clock)

    assert worker.run_once(wait_for_confirmation=False) == "suspended"
    assert db.state.jobs[1].status == "suspended"
    assert db.state.jobs[1].reason == "onchain:hash_mismatch"
    assert db.gate_open() is False
    assert len(provider.broadcast_calls) == 0

    try:
        gateway.reconcile(1, block_hash, None)
    except AnchorConflictError:
        pass
    else:
        raise AssertionError("Expected AnchorConflictError on conflicting on-chain hash")


def test_delayed_and_duplicated_rpc_responses_produce_at_most_one_valid_anchor() -> None:
    clock = _MutableClock(datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC))
    db, evidence, block_hash = _seed_block_1(clock)
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider, required_confirmations=2)
    worker = _make_worker(db, evidence, gateway, clock)

    # First cycle sends tx; receipt is not mined yet -> pending.
    assert worker.run_once(wait_for_confirmation=False) == "pending"
    attempt = db.state.jobs[1].prepared
    assert attempt is not None

    # Lease expires while confirmation is delayed -> second cycle re-sends exact same bytes,
    # hitting "already known" on the node (no duplicate tx, same tx_hash).
    clock.advance(61)
    assert worker.run_once(wait_for_confirmation=False) == "pending"
    assert len(provider.mempool) == 1

    # Third cycle encounters delayed "nonce too low" after tx is mined (1 conf) -> still idempotent.
    provider.mine_tx(attempt.tx_hash, succeed=True)
    provider.fail_next_send_rpc_error = {"code": -32000, "message": "nonce too low"}
    clock.advance(61)
    assert worker.run_once(wait_for_confirmation=False) == "pending"
    assert db.gate_open() is False

    # Second confirmation arrives -> confirmed cleanly with at most one valid anchor.
    provider.advance_blocks(1)
    clock.advance(61)
    assert worker.run_once(wait_for_confirmation=False) == "confirmed"
    assert db.gate_open() is True
    assert provider.last_anchored_id == 1
    assert provider.hashes == {1: block_hash}
    assert db.state.jobs[1].tx_hash == attempt.tx_hash
