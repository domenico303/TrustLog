from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v3_audit import release_audit, reserve_audit
from app.application.ports.v3 import CycleBusy


@pytest.fixture
def audit_schema():
    migrations = Path(__file__).resolve().parents[2] / "database/migrations"
    schema = "audit_test_" + uuid4().hex

    with psycopg.connect(autocommit=True) as setup:
        assert setup.execute("SELECT current_database()").fetchone() == ("trustlog_test",)
        setup.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            setup.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            with setup.transaction():
                for name in ("002_v2.sql", "003_audit.sql"):
                    setup.execute((migrations / name).read_text(encoding="utf-8-sig"))
            yield setup, schema
        finally:
            setup.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_two_connections_cannot_reserve_the_same_audit(audit_schema):
    setup, schema = audit_schema
    ready = Barrier(2, timeout=10)
    options = f"-c search_path={schema} -c statement_timeout=10000"

    def compete():
        with ConnectionPool(
            kwargs={"options": options}, min_size=1, max_size=1, open=False
        ) as pool:
            pool.open(wait=True, timeout=10)
            with pool.connection() as conn:
                pid = conn.execute("SELECT pg_backend_pid()").fetchone()[0]

            ready.wait()
            try:
                token = reserve_audit(pool, "ordinary")
            except CycleBusy:
                return pid, None
            return pid, token

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(compete) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]

    assert len({pid for pid, _ in results}) == 2
    winners = [token for _, token in results if token is not None]
    assert len(winners) == 1

    state = setup.execute(
        """
        SELECT audit_lease_id, audit_mode,
               audit_expires_at > clock_timestamp(), acquisition_open
        FROM v2_chain_state WHERE singleton
        """
    ).fetchone()
    assert state == (winners[0], "ordinary", True, True)


def _try_process_reservation(schema):
    with ConnectionPool(kwargs={"options": f"-c search_path={schema}"}, min_size=1, max_size=1) as pool:
        try:
            reserve_audit(pool, "ordinary")
        except CycleBusy:
            return "busy"
    return "acquired"


def test_second_process_excluded_during_reserved_audit(audit_schema):
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    _, schema = audit_schema
    with ConnectionPool(kwargs={"options": f"-c search_path={schema}"}, min_size=1, max_size=1) as owner:
        token = reserve_audit(owner, "ordinary")
        with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as workers:
            assert workers.submit(_try_process_reservation, schema).result(timeout=30) == "busy"
            assert release_audit(owner, token)
            assert workers.submit(_try_process_reservation, schema).result(timeout=30) == "acquired"


def test_expired_owner_cannot_release_new_audit(audit_schema):
    setup, schema = audit_schema
    with ConnectionPool(
        kwargs={"options": f"-c search_path={schema}"},
        min_size=1, max_size=1, open=False,
    ) as pool:
        pool.open(wait=True, timeout=10)
        first = reserve_audit(pool, "ordinary")
        setup.execute(
            "UPDATE v2_chain_state "
            "SET audit_expires_at = clock_timestamp() - interval '1 second' "
            "WHERE singleton"
        )
        assert release_audit(pool, first) is False

        second = reserve_audit(pool, "ordinary")
        assert second != first
        assert release_audit(pool, first) is False

        state_query = """
            SELECT audit_lease_id, audit_mode, audit_expires_at > clock_timestamp()
            FROM v2_chain_state WHERE singleton
        """
        assert setup.execute(state_query).fetchone() == (second, "ordinary", True)
        assert release_audit(pool, second) is True
        assert setup.execute(state_query).fetchone() == (None, None, None)


def test_audit_reader_handles_ranges_gaps_and_missing_events(audit_schema):
    from app.adapters.persistence.v3_audit_read import PostgresAuditRead

    conn, _ = audit_schema
    reader = PostgresAuditRead(conn)
    assert reader.local_ids(1, None) == ()

    for block_id in (1, 3):
        conn.execute(
            """
            INSERT INTO v2_blocks
                (block_id, source_id, submission_id, version, event_count,
                 closed_at, prev_hash, merkle_root, block_hash, signature)
            VALUES (%s, 'audit-reader', %s, 2, 1, clock_timestamp(),
                    %s, %s, %s, %s)
            """,
            (block_id, f"s{block_id}", bytes(32), b"m" * 32,
             bytes([block_id]) * 32, b"s" * 64),
        )

    assert reader.local_ids(1, 3) == (1, 3)
    assert reader.local_ids(1, 1) == (1,)
    assert reader.local_ids(2, 2) == ()
    assert reader.local_ids(2, None) == (3,)
    assert reader.load_optional(2) is None

    bundle = reader.load_optional(3)
    assert bundle is not None
    assert bundle.header.block_id == 3
    assert bundle.header.event_count == 1
    assert bundle.records == ()


def test_audit_keeps_snapshot_and_releases_lease_on_error(audit_schema):
    from app.adapters.persistence.v3_audit import PostgresAuditStore

    setup, schema = audit_schema
    with ConnectionPool(
        kwargs={"options": f"-c search_path={schema} -c statement_timeout=10000"},
        min_size=1, max_size=1, open=False, timeout=5,
    ) as pool:
        pool.open(wait=True, timeout=10)
        store = PostgresAuditStore(pool)
        failure = RuntimeError("verification interrupted")

        with pytest.raises(RuntimeError) as caught:
            with store.audit("ordinary") as reader:
                assert reader.local_ids(1, None) == ()

                # The fixture's independent connection commits this insert immediately.
                setup.execute(
                    """
                    INSERT INTO v2_blocks
                        (block_id, source_id, submission_id, version, event_count,
                         closed_at, prev_hash, merkle_root, block_hash, signature)
                    VALUES (1, 'audit-snapshot', 's1', 2, 1, clock_timestamp(),
                            %s, %s, %s, %s)
                    """,
                    (bytes(32), b"m" * 32, b"h" * 32, b"s" * 64),
                )
                assert reader.local_ids(1, None) == ()
                assert reader.load_optional(1) is None
                raise failure

        assert caught.value is failure
        assert setup.execute(
            "SELECT audit_lease_id, audit_mode, audit_expires_at "
            "FROM v2_chain_state WHERE singleton"
        ).fetchone() == (None, None, None)

        with store.audit("ordinary") as next_reader:
            assert next_reader.local_ids(1, None) == (1,)
            bundle = next_reader.load_optional(1)
            assert bundle is not None
            assert bundle.header.submission_id == "s1"


def test_database_entry_points_and_cycle_exclusion(audit_schema):
    from datetime import datetime, timezone

    from app.adapters.persistence.v2_anchors import PostgresAnchorStore
    from app.adapters.persistence.v2_blocks import PostgresBlockStore
    from app.adapters.persistence.v3_audit import build_audit_store, list_blocks
    from app.domain.v2 import GateClosed

    setup, schema = audit_schema
    with ConnectionPool(kwargs={"options": f"-c search_path={schema}"},
                        min_size=1, max_size=3) as pool:
        audits = build_audit_store(pool)
        blocks = PostgresBlockStore(pool)
        anchors = PostgresAnchorStore(pool)
        with audits.audit("ordinary"):
            with blocks.acquisition() as tx:
                with pytest.raises(GateClosed):
                    tx.reserve_next()

        setup.execute("""
            INSERT INTO v2_blocks
              (version,block_id,source_id,submission_id,merkle_root,event_count,
               closed_at,prev_hash,block_hash,signature)
            VALUES (2,1,'demo','s1',%s,1,now(),%s,%s,%s)
        """, (bytes(32), bytes(32), bytes(32), bytes(64)))
        setup.execute("UPDATE v2_chain_state SET last_block_id=1, acquisition_open=false")
        setup.execute("""
            INSERT INTO v2_anchors(block_id,status,attempts,chain_id,contract_address,
                                   tx_nonce,tx_hash,raw_tx)
            VALUES (1,'failed',5,11155111,'demo',7,'test-hash',%s)
        """, (b"signed-test",))
        opts = dict(source_id='demo', first=1, last=1, offset=0, limit=1)
        assert list_blocks(pool, **opts) == [dict(block_id=1, source_id='demo',
            submission_id='s1', event_count=1, anchor_status='failed')]
        assert list_blocks(pool, **{**opts, 'source_id': 'other'}) == []
        with audits.audit("diagnostic"):
            with pytest.raises(CycleBusy):
                anchors.request_recovery(1)
            assert anchors.claim_due(datetime.now(timezone.utc)) is None
            # Deliberately create a due candidate on another connection to
            # distinguish the worker guard from its ordinary pending filter.
            setup.execute("UPDATE v2_anchors SET status='pending'")
            assert anchors.claim_due(datetime.now(timezone.utc)) is None
            setup.execute("UPDATE v2_anchors SET status='failed'")

        assert anchors.request_recovery(1)
        assert not anchors.request_recovery(1)
        assert setup.execute("SELECT acquisition_open FROM v2_chain_state").fetchone() == (False,)
        job = anchors.claim_due(datetime.now(timezone.utc))
        assert job is not None and job.block_id == 1
        assert job.prepared.raw_tx == b"signed-test" and job.prepared.nonce == 7
        for mode in ("ordinary", "diagnostic"):
            with pytest.raises(CycleBusy), audits.audit(mode):
                pytest.fail("A claimed pending block is incompatible with audit")


def test_heartbeat_and_owner_loss(audit_schema, monkeypatch):
    from datetime import timedelta
    from threading import Event

    from app.adapters.persistence import v3_audit

    setup, schema = audit_schema
    background_renewed = Event()
    renew = v3_audit.renew_audit
    calls = []

    def observed(conn, token, duration):
        result = renew(conn, token, duration)
        calls.append(result)
        if len(calls) >= 2 and result:
            background_renewed.set()
        return result

    monkeypatch.setattr(v3_audit, "renew_audit", observed)
    with ConnectionPool(kwargs={"options": f"-c search_path={schema}"},
                        min_size=1, max_size=1) as pool:
        store = v3_audit.PostgresAuditStore(pool, timedelta(seconds=3))
        with pytest.raises(CycleBusy):
            with store.audit("ordinary") as reader:
                assert background_renewed.wait(8)
                assert reader.local_ids(1, None) == ()
                setup.execute("UPDATE v2_chain_state SET audit_expires_at = "
                              "clock_timestamp() - interval '1 second'")
                # Simulate takeover on a second connection before the first exits.
                successor = uuid4()
                setup.execute("UPDATE v2_chain_state SET audit_lease_id=%s, "
                              "audit_expires_at=clock_timestamp()+interval '1 minute'",
                              (successor,))
        assert setup.execute("SELECT audit_lease_id FROM v2_chain_state").fetchone() == (successor,)


def test_encrypted_payload_survives_storage_without_cleartext(audit_schema):
    import json
    from datetime import datetime, timezone

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app.adapters.cryptography.v2 import KeyStoreAdapter
    from app.adapters.persistence.v2_blocks import PostgresBlockStore
    from app.domain.v2 import EventV2

    setup, schema = audit_schema
    marker = "audit-payload-" + uuid4().hex
    aes, seed = uuid4().bytes + uuid4().bytes, uuid4().bytes + uuid4().bytes
    trusted = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes_raw()
    service = KeyStoreAdapter(aes, seed, trusted)
    now = datetime.now(timezone.utc)
    event = EventV2("e1", now, "external-admin", "login", {"value": marker}, {})
    sealed = service.seal(event, "demo", "qas6", 0)
    with ConnectionPool(kwargs={"options": f"-c search_path={schema}"}, min_size=1,
                        max_size=1) as pool:
        blocks = PostgresBlockStore(pool)
        with blocks.acquisition() as tx:
            block_id, prev = tx.reserve_next()
            tx.insert(service.close_block(block_id, prev, (sealed,), now))
        saved = blocks.load(block_id)
        assert service.open_event(saved.records[0]).payload == event.payload
        assert service.verify_l1(saved.records).ok and service.verify_l2(saved, prev).ok
    for table in ("v2_blocks", "v2_events", "v2_anchors"):
        rows = setup.execute(sql.SQL("SELECT to_jsonb(t) FROM {} t").format(
            sql.Identifier(table))).fetchall()
        assert rows
        encoded = json.dumps(rows)
        for value in (marker, marker.encode().hex(), aes.hex(), seed.hex()):
            assert value not in encoded
