"""Database tests for posting, recovery atomicity, conflict recompute and retry.

These tests own their schema and must run with no worker posting to the same
database; a background `python -m src.worker` would race them for recovery
orders. Set `RUN_DB_TESTS=1` and point the app env at a scratch database.
"""

import os

import pytest
from sqlalchemy import text

from src.database import engine
from src.models import metadata
from src.repositories import batches, ledger, recoveries
from src.domain.fixtures import SAMPLE


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1", reason="set RUN_DB_TESTS=1 with a reachable database",
)


@pytest.fixture(autouse=True)
def fresh_schema():
    metadata.drop_all(engine)
    metadata.create_all(engine)
    from scripts.seed_demo import seed
    seed()
    yield
    metadata.drop_all(engine)


def states():
    with engine.connect() as connection:
        return {
            account: (state["reading"], state["sequence_number"], state["version"])
            for account, state in ledger.states(connection).items()
        }


def order_and_apply(kiln, cutoff):
    order = recoveries.request(kiln, cutoff, "operator@demo.local")
    claimed = recoveries.claim_next()
    assert claimed is not None and claimed["id"] == order["id"]
    return order, recoveries.apply(claimed)


def test_seed_posts_initial_and_commit_readings():
    assert states() == {
        "KILN-5": (1188, 105, 1),
        "KILN-7": (1204, 106, 1),
        "KILN-9": (1211, 105, 1),
    }


def test_recovery_rolls_back_a_single_kiln():
    order, status = order_and_apply("KILN-7", 102)
    assert status == "applied"
    assert states()["KILN-7"] == (1195, 102, 2)
    readback = recoveries.get(order["id"])
    assert readback["posted"] is True
    assert [(entry["kiln_account"], entry["reading"]) for entry in readback["changed"]] == [
        ("KILN-7", 1195),
    ]


def test_recovery_carries_shared_transaction_to_other_kiln():
    order, status = order_and_apply("KILN-5", 101)
    assert status == "applied"
    current = states()
    assert current["KILN-5"][:2] == (1184, 101)
    assert current["KILN-9"][:2] == (1200, 101)
    changed = {entry["kiln_account"] for entry in recoveries.get(order["id"])["changed"]}
    assert changed == {"KILN-5", "KILN-9"}


def test_noop_recovery_reports_reason_without_posting():
    order, status = order_and_apply("KILN-7", 106)
    assert status == "applied"
    assert states()["KILN-7"] == (1204, 106, 1)
    readback = recoveries.get(order["id"])
    assert readback["changed"] == []
    assert readback["reason"] == "no kiln in the order needed a reading change"


def test_conflict_replans_without_partial_write():
    order = recoveries.request("KILN-5", 104, "operator@demo.local")
    payload = {
        "replay_ticket": "KILN-SHIFT-1201", "baseline_sequence": 120, "workers": 2,
        "preserve_commit_order": True, "window_ms": 100,
        "initial_readings": {"KILN-5": 1188, "KILN-9": 1211},
        "transactions": [{
            "sequence_number": 121, "last_committed": 120, "apply_ms": 5,
            "kiln_accounts": ["KILN-5"], "commit_readings": {"KILN-5": 1199},
        }],
    }
    batches.create_batch("concurrent", payload, "operator@demo.local")
    claimed = recoveries.claim_next()
    assert claimed["id"] == order["id"]
    assert recoveries.apply(claimed) == "conflict"
    pending = recoveries.get(order["id"])
    assert pending["status"] == "pending"
    assert "recompute" in pending["reason"]
    # KILN-5 still holds the concurrent posting; nothing from the order landed.
    after_conflict = states()
    assert after_conflict["KILN-5"][:2] == (1199, 121)
    assert after_conflict["KILN-9"][:2] == (1211, 120)


def test_retry_after_conflict_applies_once():
    order = recoveries.request("KILN-5", 104, "operator@demo.local")
    payload = {
        "replay_ticket": "KILN-SHIFT-1201", "baseline_sequence": 120, "workers": 1,
        "preserve_commit_order": True, "window_ms": 100,
        "initial_readings": {"KILN-5": 1188},
        "transactions": [{
            "sequence_number": 121, "last_committed": 120, "apply_ms": 5,
            "kiln_accounts": ["KILN-5"], "commit_readings": {"KILN-5": 1199},
        }],
    }
    batches.create_batch("concurrent", payload, "operator@demo.local")
    assert recoveries.apply(recoveries.claim_next()) == "conflict"
    with engine.begin() as connection:
        connection.execute(text("UPDATE recoveries SET lease_at_ms = 0 WHERE id = :id"), {"id": order["id"]})
    assert recoveries.apply(recoveries.claim_next()) == "applied"
    assert states()["KILN-5"][:2] == (1184, 104)
    # Re-running the same leased order must not post a second restore.
    with engine.connect() as connection:
        visible = [
            row for row in ledger.visible_rows(connection, "KILN-5")
            if row["entry_kind"] == "restore"
        ]
    assert len(visible) == 1


def test_replaying_an_admitted_slice_does_not_duplicate_readings():
    from src.encoding import checksum, now_ms
    from src.models import inputs

    payload = _parse(SAMPLE)
    with engine.begin() as connection:
        connection.execute(inputs.insert().values(
            id="repeat-id", label="repeat", owner="operator@demo.local",
            checksum=checksum(SAMPLE), payload=payload.model_dump(mode="json"),
            is_demo=False, created_at_ms=now_ms(),
        ))
        batches._admit(connection, "repeat-id", payload)
        batches._admit(connection, "repeat-id", payload)
    with engine.connect() as connection:
        first = connection.execute(text(
            "SELECT COUNT(*) FROM kiln_ledger WHERE source_id = 'repeat-id'"
        )).scalar_one()
    # One initial row per touched kiln (3) plus one commit row per logged
    # reading (7), and the replay added nothing on top.
    assert first == 10


def test_restore_write_is_idempotent_under_replay():
    order, _ = order_and_apply("KILN-7", 102)
    with engine.begin() as connection:
        # Attempt to post the very same restore again (simulated retry).
        ledger.restore(connection, [{
            "kiln_account": "KILN-7", "cutoff": 102,
            "entry": ledger.make_entry(
                "KILN-7", 102, 1195, "restore", "recovery", order["id"],
            ),
        }])
    with engine.connect() as connection:
        restores = [
            row for row in ledger.all_rows(connection, "KILN-7")
            if row["entry_kind"] == "restore"
        ]
    assert len(restores) == 1


def test_kiln_without_readings_at_cutoff_is_a_noop():
    payload = {
        "replay_ticket": "KILN-SHIFT-0900", "baseline_sequence": 50, "workers": 2,
        "preserve_commit_order": True, "window_ms": 100,
        "transactions": [
            {"sequence_number": 51, "last_committed": 50, "apply_ms": 10, "kiln_accounts": ["KILN-2"]},
            {"sequence_number": 52, "last_committed": 50, "apply_ms": 10, "kiln_accounts": ["KILN-2"]},
        ],
    }
    batches.create_batch("no readings", payload, "operator@demo.local")
    order, status = order_and_apply("KILN-2", 50)
    assert status == "applied"
    readback = recoveries.get(order["id"])
    assert readback["changed"] == []
    assert readback["reason"] == "no kiln in the order needed a reading change"
    assert "KILN-2" not in states()


def test_recovery_to_baseline_reading_uses_initial_entry():
    order, status = order_and_apply("KILN-7", 100)
    assert status == "applied"
    assert states()["KILN-7"] == (1190, 100, 2)
    readback = recoveries.get(order["id"])
    assert [(entry["kiln_account"], entry["reading"]) for entry in readback["changed"]] == [
        ("KILN-7", 1190),
    ]


def test_shared_transaction_rolls_back_every_kiln_it_touched():
    # One transaction writes KILN-5 and KILN-2. Rolling KILN-5 back must also
    # restore KILN-2, even though KILN-2's reading value is unchanged, because
    # the transaction is withdrawn for both kilns together.
    payload = {
        "replay_ticket": "KILN-SHIFT-1401", "baseline_sequence": 140, "workers": 1,
        "preserve_commit_order": True, "window_ms": 50,
        "initial_readings": {"KILN-5": 1188, "KILN-2": 900},
        "transactions": [
            {"sequence_number": 141, "last_committed": 140, "apply_ms": 5,
             "kiln_accounts": ["KILN-5", "KILN-2"],
             "commit_readings": {"KILN-5": 1300, "KILN-2": 900}},
        ],
    }
    batches.create_batch("shared", payload, "operator@demo.local")
    order = recoveries.request("KILN-5", 140, "operator@demo.local")
    assert set(order["plan"]["affected"]) == {"KILN-5", "KILN-2"}
    claimed = recoveries.claim_next()
    assert recoveries.apply(claimed) == "applied"
    readback = recoveries.get(order["id"])
    changed = {entry["kiln_account"]: (entry["reading"], entry["sequence_number"])
               for entry in readback["changed"]}
    assert changed == {"KILN-5": (1188, 140), "KILN-2": (900, 140)}
    assert {entry["kiln_account"] for entry in readback["inspected"]} == {"KILN-5", "KILN-2"}


def test_noop_order_reports_inspected_without_changed():
    order, status = order_and_apply("KILN-7", 106)
    assert status == "applied"
    readback = recoveries.get(order["id"])
    assert readback["changed"] == []
    assert [entry["kiln_account"] for entry in readback["inspected"]] == ["KILN-7"]


def _parse(payload):
    from src.domain.inputs import Payload
    return Payload.model_validate(payload)
