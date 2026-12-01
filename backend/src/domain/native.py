import json

from sqlalchemy import Engine, text

from .inputs import Payload


CHECK_LOG = text("""
    SELECT SUM(apply_ms) AS duration, COUNT(*) AS event_count,
           MIN(sequence_number) AS first_event, MAX(sequence_number) AS last_event
    FROM JSON_TABLE(:events, '$[*]' COLUMNS(
        sequence_number BIGINT PATH '$.sequence_number',
        apply_ms BIGINT PATH '$.apply_ms'
    )) AS batch_events
""")


def verify_log(payload: Payload, db: Engine) -> dict:
    with db.connect() as connection:
        imported = connection.execute(
            CHECK_LOG, {"events": json.dumps(payload.model_dump()["transactions"])},
        ).mappings().one()
    count = len(payload.transactions)
    serial = sum(tx.apply_ms for tx in payload.transactions)
    if not (
        imported["duration"] == serial and imported["event_count"] == count
        and imported["first_event"] == payload.baseline_sequence + 1
        and imported["last_event"] == payload.baseline_sequence + count
    ):
        raise ValueError("MySQL import counters disagree with the source replay model")
    return {"method": "mysql_json_table", "events": count, "serial_ms": serial, "matched": True}
