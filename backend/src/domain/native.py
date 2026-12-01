import json

from sqlalchemy import Engine, text

from .inputs import Payload


CHECK_LOG = text("""
    SELECT SUM(apply_ms) AS duration, COUNT(*) AS event_count,
           MIN(sequence_number) AS first_event, MAX(sequence_number) AS last_event,
           COALESCE(SUM(JSON_LENGTH(kiln_accounts)), 0) AS accounts,
           COALESCE(SUM(JSON_LENGTH(commit_readings)), 0) AS readings
    FROM JSON_TABLE(:events, '$[*]' COLUMNS(
        sequence_number BIGINT PATH '$.sequence_number',
        apply_ms BIGINT PATH '$.apply_ms',
        kiln_accounts JSON PATH '$.kiln_accounts',
        commit_readings JSON PATH '$.commit_readings'
    )) AS batch_events
""")


def verify_log(payload: Payload, db: Engine) -> dict:
    events = json.dumps(payload.model_dump(mode="json")["transactions"])
    with db.connect() as connection:
        imported = connection.execute(CHECK_LOG, {"events": events}).mappings().one()
    count = len(payload.transactions)
    serial = sum(tx.apply_ms for tx in payload.transactions)
    if not (
        imported["duration"] == serial and imported["event_count"] == count
        and imported["first_event"] == payload.baseline_sequence + 1
        and imported["last_event"] == payload.baseline_sequence + count
    ):
        raise ValueError("MySQL import counters disagree with the source replay model")
    accounts = sum(len(tx.kiln_accounts) for tx in payload.transactions)
    readings = sum(len(tx.commit_readings) for tx in payload.transactions)
    if imported["accounts"] != accounts or imported["readings"] != readings:
        raise ValueError("MySQL import counters disagree with the logged kiln readings")
    return {
        "method": "mysql_json_table", "events": count, "serial_ms": serial,
        "kiln_accounts": accounts, "commit_readings": readings, "matched": True,
    }
