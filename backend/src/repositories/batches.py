from sqlalchemy import select

from src.constants import Action
from src.database import engine
from src.domain.inputs import Payload
from src.encoding import checksum, new_id, now_ms
from src.models import inputs, log_transactions
from src.repositories import ledger
from src.repositories.audit import record


def _admit(connection, batch_id: str, payload) -> None:
    """Record the slice's structural log and reading journal in the batch transaction.

    The transaction rows are the structural record recovery uses to chase
    co-written kilns; the journal rows are the readings recovery reads back.
    Both are keyed so re-admitting the same slice is a no-op.
    """
    existing = {
        row[0] for row in connection.execute(
            select(log_transactions.c.sequence_number).where(
                log_transactions.c.input_id == batch_id,
            )
        )
    }
    rows = [
        {
            "input_id": batch_id,
            "sequence_number": transaction.sequence_number,
            "baseline_sequence": payload.baseline_sequence,
            "last_committed": transaction.last_committed,
            "kiln_accounts": list(transaction.kiln_accounts),
            "commit_readings": dict(transaction.commit_readings) or None,
            "recorded_at_ms": now_ms(),
        }
        for transaction in payload.transactions
        if transaction.sequence_number not in existing
    ]
    if rows:
        connection.execute(log_transactions.insert(), rows)
    ledger.append(connection, ledger.entries_for_payload(batch_id, payload))


def create_batch(label: str, payload: dict, owner: str):
    parsed = Payload.model_validate(payload)
    row = {
        "id": new_id(), "label": label, "owner": owner, "payload": payload,
        "checksum": checksum(payload), "is_demo": False, "created_at_ms": now_ms(),
    }
    with engine.begin() as connection:
        connection.execute(inputs.insert().values(**row))
        _admit(connection, row["id"], parsed)
        record(connection, owner, Action.NEW_INPUT, row["id"])
    return row


def read_batch(batch_id: str):
    with engine.connect() as connection:
        row = connection.execute(select(inputs).where(inputs.c.id == batch_id)).mappings().first()
        return dict(row) if row else None


def list_batches(limit: int, offset: int):
    columns = [column for column in inputs.c if column.name != "payload"]
    query = select(*columns).order_by(inputs.c.created_at_ms.desc(), inputs.c.id.desc())
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query.limit(limit).offset(offset)).mappings()]
