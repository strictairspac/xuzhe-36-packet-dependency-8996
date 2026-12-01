from sqlalchemy import select

from src.encoding import now_ms
from src.models import kiln_ledger, kiln_state
from src.repositories.seed import insert_if_missing


def reading_value(value):
    """Normalise a logged reading to a stable Python number.

    JSON columns can return ints as ints and floats as floats; normalising
    keeps comparisons and read-back consistent across drivers.
    """
    if isinstance(value, bool):
        raise ValueError("a kiln reading cannot be a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("a kiln reading must be finite")
        return int(value) if value.is_integer() else value
    raise ValueError("a kiln reading must be a number")


def same_reading(left, right) -> bool:
    return reading_value(left) == reading_value(right)


def make_entry(account, sequence, reading, kind, source_kind, source_id):
    """Build one journal row. The dedupe key makes every posting replay-safe."""
    return {
        "kiln_account": account,
        "sequence_number": int(sequence),
        "reading": reading_value(reading),
        "entry_kind": str(kind),
        "source_kind": source_kind,
        "source_id": source_id,
        "dedupe_key": f"{source_kind}:{source_id}:{kind}:{account}:{int(sequence)}",
        "recorded_at_ms": now_ms(),
    }


def entries_for_payload(input_id: str, payload) -> list[dict]:
    """Initial readings and the reading after every commit in one log slice."""
    entries = [
        make_entry(account, payload.baseline_sequence, reading, "initial", "input", input_id)
        for account, reading in sorted(payload.initial_readings.items())
    ]
    for transaction in payload.transactions:
        for account, reading in sorted(transaction.commit_readings.items()):
            entries.append(make_entry(
                account, transaction.sequence_number, reading, "commit", "input", input_id,
            ))
    return entries


def _visible(query):
    return query.where(kiln_ledger.c.superseded_at_ms.is_(None))


def visible_rows(connection, account: str | None = None):
    query = select(kiln_ledger).where(kiln_ledger.c.superseded_at_ms.is_(None))
    if account is not None:
        query = query.where(kiln_ledger.c.kiln_account == account)
    return connection.execute(query.order_by(
        kiln_ledger.c.kiln_account, kiln_ledger.c.sequence_number, kiln_ledger.c.id,
    )).mappings().all()


def all_rows(connection, account: str | None = None):
    query = select(kiln_ledger)
    if account is not None:
        query = query.where(kiln_ledger.c.kiln_account == account)
    return connection.execute(query.order_by(
        kiln_ledger.c.kiln_account, kiln_ledger.c.sequence_number, kiln_ledger.c.id,
    )).mappings().all()

def current(connection, account: str):
    return connection.execute(
        _visible(select(kiln_ledger).where(kiln_ledger.c.kiln_account == account))
        .order_by(kiln_ledger.c.sequence_number.desc(), kiln_ledger.c.id.desc())
        .limit(1)
    ).mappings().first()


def account_journal(connection, account: str):
    return connection.execute(
        select(kiln_ledger).where(kiln_ledger.c.kiln_account == account)
        .order_by(kiln_ledger.c.sequence_number, kiln_ledger.c.id)
    ).mappings().all()


def states(connection, accounts=None):
    statement = select(kiln_state).where(kiln_state.c.version > 0).order_by(kiln_state.c.kiln_account)
    if accounts is not None:
        accounts = list(accounts)
        if not accounts:
            return {}
        statement = statement.where(kiln_state.c.kiln_account.in_(accounts))
    return {row["kiln_account"]: dict(row) for row in connection.execute(statement).mappings()}


def lock_states(connection, accounts) -> dict:
    """Create-then-lock the current-state rows, in a fixed order, for every writer.

    Holding these row locks is what serialises posting against a recovery:
    the recovery compares versions under the lock, and a concurrent posting
    cannot slip in between the comparison and the write.
    """
    accounts = sorted(set(accounts))
    if not accounts:
        return {}
    for account in accounts:
        insert_if_missing(connection, kiln_state, {
            "kiln_account": account, "reading": 0, "sequence_number": 0,
            "version": 0, "updated_at_ms": now_ms(),
        }, "kiln_account")
    rows = connection.execute(
        select(kiln_state).where(kiln_state.c.kiln_account.in_(accounts))
        .order_by(kiln_state.c.kiln_account).with_for_update()
    ).mappings()
    return {row["kiln_account"]: dict(row) for row in rows}


def _seen_keys(connection, accounts) -> set:
    if not accounts:
        return set()
    rows = connection.execute(
        select(kiln_ledger.c.dedupe_key).where(kiln_ledger.c.kiln_account.in_(sorted(accounts)))
    )
    return {row[0] for row in rows}


def _refresh(connection, account: str, *, bump: bool):
    """Point the state row at the newest visible journal row."""
    newest = current(connection, account)
    state = connection.execute(
        select(kiln_state).where(kiln_state.c.kiln_account == account).with_for_update()
    ).mappings().first()
    if newest is None:
        if state is not None:
            connection.execute(kiln_state.delete().where(kiln_state.c.kiln_account == account))
        return
    if state is None:
        connection.execute(kiln_state.insert().values(
            kiln_account=account, reading=newest["reading"],
            sequence_number=newest["sequence_number"], version=1, updated_at_ms=now_ms(),
        ))
        return
    connection.execute(kiln_state.update().where(kiln_state.c.kiln_account == account).values(
        reading=newest["reading"], sequence_number=newest["sequence_number"],
        version=state["version"] + (1 if bump else 0), updated_at_ms=now_ms(),
    ))


def append(connection, entries) -> list[dict]:
    """Admit journal rows and advance state. Callers must be in a transaction.

    Rows whose dedupe key already exists are skipped, so replaying an
    admission (worker retry, seed rerun) never posts the same reading twice.
    Only accounts that received a new row are re-read and version-bumped.
    """
    entries = [entry for entry in entries if entry is not None]
    if not entries:
        return []
    accounts = sorted({entry["kiln_account"] for entry in entries})
    lock_states(connection, accounts)
    seen = _seen_keys(connection, accounts)
    fresh = [entry for entry in entries if entry["dedupe_key"] not in seen]
    if fresh:
        connection.execute(kiln_ledger.insert(), fresh)
    for account in sorted({entry["kiln_account"] for entry in fresh}):
        _refresh(connection, account, bump=True)
    return fresh


def restore(connection, posts) -> list[dict]:
    """Roll kilns back together. Callers must already hold the state locks.

    Each post is one kiln to change:
      {"kiln_account": ..., "cutoff": int | None, "entry": dict | None}
    `cutoff` bounds which later rows are superseded (None means every visible
    row is withdrawn, used when a kiln had no reading at that point at all).
    `entry` is the restore row to append, or None to leave the kiln empty.
    """
    posts = [post for post in posts if post is not None]
    accounts = sorted({post["kiln_account"] for post in posts})
    if not accounts:
        return []
    lock_states(connection, accounts)
    for post in posts:
        cutoff = post.get("cutoff")
        statement = kiln_ledger.update().where(
            kiln_ledger.c.kiln_account == post["kiln_account"],
            kiln_ledger.c.superseded_at_ms.is_(None),
        ).values(superseded_at_ms=now_ms())
        if cutoff is not None:
            statement = statement.where(kiln_ledger.c.sequence_number > cutoff)
        connection.execute(statement)
    requested = [post["entry"] for post in posts if post.get("entry") is not None]
    seen = _seen_keys(connection, accounts)
    fresh = [entry for entry in requested if entry["dedupe_key"] not in seen]
    if fresh:
        connection.execute(kiln_ledger.insert(), fresh)
    for account in accounts:
        _refresh(connection, account, bump=True)
    return fresh
