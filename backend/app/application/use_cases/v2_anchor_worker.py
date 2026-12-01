"""V2 anchoring worker (AnchorBlockUseCase).

Rules agreed with feature/database and feature/blockchain:

* ``claim_due()`` grants a 60 s lease and does NOT increment the attempts;
* ``retry_at()`` records a failure; at the fifth one the job becomes ``failed``;
* ``save_prepared()`` always precedes ``broadcast()``: a later worker that receives
  ``job.prepared`` finds the signed bytes and the ``tx_hash`` to reconcile;
* no SQL lock is held during network calls: every mutation checks the lease and may
  raise ``StaleClaim``.

Before every publication the block is reloaded and verified (L1 and L2); on any
anomaly the job is suspended and nothing is published.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from app.application.ports.v2 import AnchorGateway, AnchorStore, BlockStore, EvidenceService
from app.domain.v2 import AnchorJob, BlockBundle, CheckResult, PreparedTx, StaleClaim

log = logging.getLogger("trustlog.worker")

RETRY_DELAY = timedelta(seconds=30)
LEASE = timedelta(seconds=60)  # AnchorStore lease (feature/database)
LEASE_MARGIN = timedelta(seconds=15)  # stop waiting well before the lease expires
POLL_INTERVAL = 5.0
ZERO_HASH = bytes(32)

type CycleResult = Literal["idle", "confirmed", "pending", "retry", "suspended", "stale"]


@dataclass(frozen=True)
class AnchorObservation:
    """Last state seen by the worker for a block (process memory only)."""

    block_id: int
    status: str
    tx_hash: str | None
    attempts: int
    reason: str
    at: datetime


class AnchorJournal:
    """In-memory record of what the worker observed, for the status page."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_block: dict[int, AnchorObservation] = {}

    def note(self, observation: AnchorObservation) -> None:
        with self._lock:
            previous = self._by_block.get(observation.block_id)
            if previous and observation.tx_hash is None:
                observation = AnchorObservation(
                    observation.block_id,
                    observation.status,
                    previous.tx_hash,
                    observation.attempts,
                    observation.reason,
                    observation.at,
                )
            self._by_block[observation.block_id] = observation

    def get(self, block_id: int) -> AnchorObservation | None:
        with self._lock:
            return self._by_block.get(block_id)


def expected_prev_hash(blocks: BlockStore, block_id: int) -> bytes:
    """Predecessor hash for L2: ``load(id - 1).block_hash`` or 32 zero bytes."""
    return ZERO_HASH if block_id <= 1 else blocks.load(block_id - 1).block_hash


def _issue_codes(*results: CheckResult) -> str:
    return ",".join(sorted({i.code for r in results for i in r.issues})) or "unknown"


class _Suspend(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AnchorWorker:
    def __init__(
        self,
        blocks: BlockStore,
        anchors: AnchorStore,
        evidence: EvidenceService,
        gateway: AnchorGateway,
        journal: AnchorJournal | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        retry_delay: timedelta = RETRY_DELAY,
        sleep: Callable[[float], object] | None = None,
        poll_interval: float = POLL_INTERVAL,
        lease: timedelta = LEASE,
    ) -> None:
        self._blocks = blocks
        self._anchors = anchors
        self._evidence = evidence
        self._gateway = gateway
        self._journal = journal or AnchorJournal()
        self._clock = clock
        self._retry_delay = retry_delay
        self._stop = threading.Event()
        # Default sleep wakes up as soon as a stop is requested.
        self._sleep = sleep or self._stop.wait
        self._poll_interval = poll_interval
        self._lease = lease
        self._wait_until: datetime | None = None
        self._cycle_lock = threading.Lock()  # one cycle at a time in this process

    @property
    def journal(self) -> AnchorJournal:
        return self._journal

    def request_stop(self) -> None:
        self._stop.set()

    def clear_stop(self) -> None:
        self._stop.clear()

    def run_once(self, wait_for_confirmation: bool = True) -> CycleResult:
        """One cycle: claim, verify, then prepare/broadcast or reconcile.

        With ``wait_for_confirmation`` the worker polls the network while its lease is
        valid (no SQL lock held); without it, a transaction still pending becomes due
        again when the lease expires.
        """
        with self._cycle_lock:
            claimed_at = self._clock()
            job = self._anchors.claim_due(claimed_at)
            if job is None:
                return "idle"
            self._wait_until = (
                claimed_at + self._lease - LEASE_MARGIN if wait_for_confirmation else None
            )
            try:
                return self._process(job)
            except StaleClaim:
                log.warning("lease lost on block %s: another worker owns the job", job.block_id)
                return "stale"

    # -- cycle --------------------------------------------------------------------------

    def _process(self, job: AnchorJob) -> CycleResult:
        tx_hash = job.prepared.tx_hash if job.prepared else None
        try:
            bundle = self._verified_bundle(job)
            self._check_onchain(job, bundle, attempt_known=job.prepared is not None)
            if job.prepared is None:
                attempt = self._gateway.prepare(job.block_id, bundle.block_hash)
                # Before touching the network: durable reconciliation data.
                self._anchors.save_prepared(job, attempt)
                tx_hash = attempt.tx_hash
                self._note(job, "prepared", tx_hash, "saved before broadcast")
                return self._broadcast_and_wait(job, attempt)
            return self._reconcile(job, job.prepared)
        except _Suspend as stop:
            self._anchors.suspend(job, stop.reason)
            self._note(job, "suspended", tx_hash, stop.reason)
            log.error("anchoring suspended for block %s: %s", job.block_id, stop.reason)
            return "suspended"
        except StaleClaim:
            raise
        except Exception as exc:  # transient error (RPC, timeout, momentary DB failure)
            reason = f"transient:{type(exc).__name__}"
            self._anchors.retry_at(job, self._clock() + self._retry_delay, reason)
            self._note(job, "retry", tx_hash, reason, attempts=job.attempts + 1)
            log.warning("block %s: attempt %s failed (%s)", job.block_id, job.attempts + 1, exc)
            return "retry"

    def _verified_bundle(self, job: AnchorJob) -> BlockBundle:
        bundle = self._blocks.load(job.block_id)
        if bundle.header.block_id != job.block_id or bundle.block_hash != job.block_hash:
            raise _Suspend("integrity:block_hash_differs_from_job")
        l1 = self._evidence.verify_l1(bundle.records)
        l2 = self._evidence.verify_l2(bundle, expected_prev_hash(self._blocks, job.block_id))
        if not (l1.ok and l2.ok):
            raise _Suspend(f"integrity:{_issue_codes(l1, l2)}")
        return bundle

    def _check_onchain(self, job: AnchorJob, bundle: BlockBundle, attempt_known: bool) -> None:
        onchain = self._gateway.read_hash(job.block_id)
        if onchain is None:
            return
        if onchain != bundle.block_hash:
            raise _Suspend("onchain:hash_mismatch")
        if not attempt_known:
            # Value already on-chain but no recorded attempt: it cannot be tied to a
            # tx_hash automatically, so it needs a manual recovery.
            raise _Suspend("onchain:anchored_without_recorded_attempt")

    def _reconcile(self, job: AnchorJob, attempt: PreparedTx) -> CycleResult:
        status = self._gateway.status(attempt.tx_hash)
        if status == "confirmed":
            return self._finalize(job, attempt.tx_hash)
        if status == "failed":
            raise _Suspend("tx:reverted")
        # Pending or unknown to the node: re-send the SAME bytes (same nonce and
        # tx_hash), so a second independent publication cannot happen.
        return self._broadcast_and_wait(job, attempt)

    def _broadcast_and_wait(self, job: AnchorJob, attempt: PreparedTx) -> CycleResult:
        sent = self._gateway.broadcast(attempt)
        if sent.lower() != attempt.tx_hash.lower():
            raise _Suspend("tx:hash_differs_from_prepared")
        self._anchors.mark_broadcast(job, attempt.tx_hash)
        while True:
            status = self._gateway.status(attempt.tx_hash)
            if status == "confirmed":
                result = self._finalize(job, attempt.tx_hash)
                if result == "confirmed" or not self._can_wait():
                    return result
            elif status == "failed":
                raise _Suspend("tx:reverted")
            elif not self._can_wait():
                break
            self._sleep(self._poll_interval)
        # Waiting for confirmations is not a failure: no attempt is consumed. The job
        # becomes due again when the lease (60 s) expires.
        self._note(job, "pending", attempt.tx_hash, "awaiting confirmations")
        return "pending"

    def _finalize(self, job: AnchorJob, tx_hash: str) -> CycleResult:
        onchain = self._gateway.read_hash(job.block_id)
        if onchain is None:
            self._note(job, "pending", tx_hash, "receipt ok, contract not readable yet")
            return "pending"
        if onchain != job.block_hash:
            raise _Suspend("onchain:hash_mismatch")
        self._anchors.confirm(job, tx_hash)  # reopens the gate unless otherwise suspended
        self._note(job, "confirmed", tx_hash, "contract value matches block_hash")
        log.info("block %s confirmed, tx %s", job.block_id, tx_hash)
        return "confirmed"

    def _can_wait(self) -> bool:
        if self._wait_until is None or self._stop.is_set():
            return False
        return self._clock() + timedelta(seconds=self._poll_interval) < self._wait_until

    def _note(
        self,
        job: AnchorJob,
        status: str,
        tx_hash: str | None,
        reason: str,
        attempts: int | None = None,
    ) -> None:
        self._journal.note(
            AnchorObservation(
                job.block_id,
                status,
                tx_hash,
                job.attempts if attempts is None else attempts,
                reason,
                self._clock(),
            )
        )


class WorkerLoop:
    """Run the worker in a thread of the backend process (modular monolith)."""

    def __init__(self, worker: AnchorWorker, interval: float = 5.0) -> None:
        self._worker = worker
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._worker.clear_stop()
        self._thread = threading.Thread(target=self._run, name="anchor-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._worker.request_stop()
        if self._thread:
            self._thread.join(timeout)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                result = self._worker.run_once()
            except Exception:  # the thread must survive an unexpected error
                log.exception("worker cycle interrupted")
                result = "idle"
            # Work found: go on immediately; otherwise wait for the interval.
            if result in ("idle", "pending", "retry", "stale"):
                self._stop.wait(self._interval)
