from sqlalchemy import and_, or_, select

from src.constants import (
    Action, EntryKind, LEASE_MS, RECOVERY_ATTEMPTS, RECOVERY_BACKOFF_MS, RecoveryStatus,
)
from src.database import engine
from src.domain.recovery import Commit, Observation, closure
from src.encoding import new_id, now_ms
from src.models import log_transactions, recoveries, recovery_entries
from src.repositories import ledger
from src.repositories.audit import record


def _commits(connection) -> list[Commit]:
    return [
        Commit(sequence_number=row["sequence_number"], kiln_accounts=tuple(row["kiln_accounts"]))
        for row in connection.execute(
            select(log_transactions.c.sequence_number, log_transactions.c.kiln_accounts)
            .order_by(log_transactions.c.sequence_number)
        ).mappings()
    ]


def _journal(connection) -> dict[str, list[Observation]]:
    journal: dict[str, list[Observation]] = {}
    for row in ledger.all_rows(connection):
        journal.setdefault(row["kiln_account"], []).append(Observation(
            sequence_number=row["sequence_number"],
            reading=ledger.reading_value(row["reading"]),
            visible=row["superseded_at_ms"] is None,
        ))
    return journal


def _plan(connection, kiln: str, cutoff: int) -> dict:
    plan = closure(_commits(connection), _journal(connection), kiln, cutoff)
    versions = ledger.states(connection, plan.affected)
    return {
        "kiln": plan.kiln,
        "cutoff_sequence": plan.cutoff_sequence,
        "affected": plan.affected,
        "withdrawn_sequences": plan.withdrawn,
        "targets": {
            account: {
                "reading": target.reading,
                "from_reading": target.from_reading,
                "from_sequence": target.from_sequence,
                "needs_change": target.needs_change,
                "reason": target.reason,
            }
            for account, target in plan.targets.items()
        },
        "fingerprint": {account: versions.get(account, {}).get("version", 0) for account in plan.affected},
    }


def request(kiln: str, cutoff: int, actor: str) -> dict:
    """Validate and queue one recovery order, capturing its closure at request time."""
    with engine.begin() as connection:
        try:
            plan = _plan(connection, kiln, cutoff)
        except LookupError as error:
            raise ValueError(str(error)) from error
        row = {
            "id": new_id(), "kiln_account": kiln, "cutoff_sequence": cutoff, "actor": actor,
            "status": RecoveryStatus.PENDING, "reason": "queued; waiting for the worker to apply it",
            "plan": plan, "created_at_ms": now_ms(), "applied_at_ms": None, "attempts": 0,
            "claim": None, "lease_at_ms": None,
        }
        connection.execute(recoveries.insert().values(**row))
        record(connection, actor, Action.RECOVERY_REQUEST, row["id"])
    return get(row["id"])


def claim_next():
    """Lease the oldest pending, or stale applying, order. One order per call."""
    with engine.begin() as connection:
        now = now_ms()
        claimable = or_(
            and_(
                recoveries.c.status == RecoveryStatus.PENDING,
                or_(recoveries.c.lease_at_ms.is_(None), recoveries.c.lease_at_ms <= now),
            ),
            and_(recoveries.c.status == RecoveryStatus.APPLYING, recoveries.c.lease_at_ms <= now),
        )
        row = connection.execute(
            select(recoveries).where(claimable)
            .order_by(recoveries.c.created_at_ms, recoveries.c.id)
            .limit(1).with_for_update(skip_locked=True)
        ).mappings().first()
        if row is None:
            return None
        if row["attempts"] >= RECOVERY_ATTEMPTS:
            connection.execute(recoveries.update().where(recoveries.c.id == row["id"]).values(
                status=RecoveryStatus.FAILED, claim=None, lease_at_ms=None,
                reason="Recovery could not be applied after repeated attempts",
            ))
            record(connection, row["actor"], Action.RECOVERY_FAILED, row["id"])
            return None
        claim = new_id()
        connection.execute(recoveries.update().where(recoveries.c.id == row["id"]).values(
            status=RecoveryStatus.APPLYING, attempts=row["attempts"] + 1,
            claim=claim, lease_at_ms=now + LEASE_MS,
        ))
        return {
            "id": row["id"], "claim": claim, "actor": row["actor"],
            "kiln": row["kiln_account"], "cutoff": row["cutoff_sequence"], "plan": row["plan"],
        }


def apply(order: dict) -> str:
    """Post the whole recovery in one transaction. Returns the resulting status.

    Every affected kiln is written together. If any of them gained a journal
    entry after the plan was captured, nothing is written: the order is
    replanned from the current log and returned to the queue, so it is
    recomputed rather than half-applied.
    """
    recovery_id = order["id"]
    claim = order["claim"]
    actor = order["actor"]
    with engine.begin() as connection:
        held = connection.execute(
            select(recoveries.c.claim, recoveries.c.status)
            .where(recoveries.c.id == recovery_id).with_for_update()
        ).mappings().first()
        if held is None or held["claim"] != claim or held["status"] != RecoveryStatus.APPLYING:
            return "stale"

        plan = order["plan"]
        affected = list(plan["affected"])
        versions = ledger.lock_states(connection, affected)
        fingerprint = plan.get("fingerprint", {})
        conflicts = [
            {
                "kiln_account": account,
                "planned_version": fingerprint.get(account, 0),
                "actual_version": versions.get(account, {}).get("version", 0),
            }
            for account in affected
            if versions.get(account, {}).get("version", 0) != fingerprint.get(account, 0)
        ]
        if conflicts:
            replanned = _plan(connection, plan["kiln"], plan["cutoff_sequence"])
            connection.execute(recoveries.update().where(recoveries.c.id == recovery_id).values(
                status=RecoveryStatus.PENDING, claim=None,
                lease_at_ms=now_ms() + RECOVERY_BACKOFF_MS,
                attempts=0,
                plan=replanned,
                reason="involved kilns gained new entries during recovery; order returned for recompute",
            ))
            record(connection, actor, Action.RECOVERY_CONFLICT, recovery_id)
            return RecoveryStatus.CONFLICT

        posts, postings = [], []
        changed_accounts = []
        for account in affected:
            target = plan["targets"][account]
            state = versions.get(account) or {}
            # lock_states materialises a version-0 placeholder for accounts it
            # had never seen; that is not a real reading to roll back.
            has_state = state.get("version", 0) > 0
            to_reading = target["reading"]
            needs_change = target["needs_change"] or (
                has_state and (to_reading is None or not ledger.same_reading(state.get("reading"), to_reading))
            )
            if needs_change:
                changed_accounts.append(account)
            if to_reading is None:
                posts.append({"kiln_account": account, "cutoff": None, "entry": None})
            elif needs_change:
                posts.append({
                    "kiln_account": account,
                    "cutoff": plan["cutoff_sequence"],
                    "entry": ledger.make_entry(
                        account, plan["cutoff_sequence"], to_reading, EntryKind.RESTORE,
                        "recovery", recovery_id,
                    ),
                })
            postings.append({
                "recovery_id": recovery_id, "kiln_account": account,
                "from_reading": state.get("reading"), "from_sequence": state.get("sequence_number"),
                "to_reading": ledger.reading_value(to_reading) if to_reading is not None else None,
                "to_sequence": plan["cutoff_sequence"], "entry_kind": EntryKind.RESTORE,
                "changed": bool(needs_change),
            })

        if not changed_accounts:
            for posting in postings:
                _record_entry(connection, posting)
            connection.execute(recoveries.update().where(recoveries.c.id == recovery_id).values(
                status=RecoveryStatus.APPLIED, claim=None, lease_at_ms=None,
                applied_at_ms=now_ms(),
                reason="no kiln in the order needed a reading change",
            ))
            record(connection, actor, Action.RECOVERY_APPLIED, recovery_id)
            return RecoveryStatus.APPLIED

        ledger.restore(connection, posts)
        for posting in postings:
            _record_entry(connection, posting)
        connection.execute(recoveries.update().where(recoveries.c.id == recovery_id).values(
            status=RecoveryStatus.APPLIED, claim=None, lease_at_ms=None,
            applied_at_ms=now_ms(), reason=None,
        ))
        record(connection, actor, Action.RECOVERY_APPLIED, recovery_id)
        return RecoveryStatus.APPLIED


def _record_entry(connection, posting):
    values = dict(posting)
    existing = connection.execute(
        select(recovery_entries.c.recovery_id).where(
            recovery_entries.c.recovery_id == posting["recovery_id"],
            recovery_entries.c.kiln_account == posting["kiln_account"],
        )
    ).first()
    if existing is None:
        connection.execute(recovery_entries.insert().values(**values))
    else:
        connection.execute(
            recovery_entries.update().where(
                recovery_entries.c.recovery_id == posting["recovery_id"],
                recovery_entries.c.kiln_account == posting["kiln_account"],
            ).values(**values)
        )


def get(recovery_id: str):
    with engine.connect() as connection:
        row = connection.execute(
            select(recoveries).where(recoveries.c.id == recovery_id)
        ).mappings().first()
        if row is None:
            return None
        entries = connection.execute(
            select(recovery_entries).where(recovery_entries.c.recovery_id == recovery_id)
            .order_by(recovery_entries.c.kiln_account)
        ).mappings().all()
        result = _public(row)
        result["changed"] = [_public_entry(entry) for entry in entries if entry["changed"]]
        result["inspected"] = [_public_entry(entry) for entry in entries]
        result["plan"] = row["plan"]
        return result


def list_recoveries(limit: int, offset: int):
    columns = [column for column in recoveries.c if column.name not in {"claim", "lease_at_ms", "plan"}]
    query = select(*columns).order_by(recoveries.c.created_at_ms.desc(), recoveries.c.id.desc())
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query.limit(limit).offset(offset)).mappings()]


def requeue(recovery_id: str, actor: str) -> dict | None:
    """Return a failed order to the queue, replanning it from the current journal."""
    with engine.begin() as connection:
        row = connection.execute(
            select(recoveries).where(recoveries.c.id == recovery_id).with_for_update()
        ).mappings().first()
        if row is None or row["status"] != RecoveryStatus.FAILED:
            return None
        plan = _plan(connection, row["kiln_account"], row["cutoff_sequence"])
        connection.execute(recoveries.update().where(recoveries.c.id == recovery_id).values(
            status=RecoveryStatus.PENDING, attempts=0, claim=None, lease_at_ms=None,
            plan=plan, reason=f"requeued by {actor}",
        ))
        record(connection, actor, Action.RECOVERY_REQUEST, recovery_id)
    return get(recovery_id)


def _public(row):
    return {
        "id": row["id"], "kiln_account": row["kiln_account"],
        "cutoff_sequence": row["cutoff_sequence"], "actor": row["actor"],
        "status": row["status"], "reason": row["reason"],
        "posted": row["status"] == RecoveryStatus.APPLIED,
        "created_at_ms": row["created_at_ms"], "applied_at_ms": row["applied_at_ms"],
        "attempts": row["attempts"],
    }


def _public_entry(entry):
    return {
        "kiln_account": entry["kiln_account"],
        "reading": entry["to_reading"], "sequence_number": entry["to_sequence"],
        "from_reading": entry["from_reading"], "from_sequence": entry["from_sequence"],
        "entry_kind": entry["entry_kind"],
    }
