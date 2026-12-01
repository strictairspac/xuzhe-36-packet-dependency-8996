from sqlalchemy import (
    JSON, BigInteger, Boolean, Column, ForeignKey, Index, Integer, MetaData, String, Table, Text,
    UniqueConstraint,
)


metadata = MetaData()
users = Table(
    "users", metadata,
    Column("email", String(160), primary_key=True),
    Column("role", String(16), nullable=False),
    Column("password_hash", String(256), nullable=False),
)
inputs = Table(
    "input_batches", metadata,
    Column("id", String(36), primary_key=True),
    Column("label", String(100), nullable=False),
    Column("owner", String(160), ForeignKey("users.email"), nullable=False),
    Column("checksum", String(64), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("is_demo", Boolean, nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
)
runs = Table(
    "runs", metadata,
    Column("id", String(36), primary_key=True),
    Column("input_id", String(36), ForeignKey("input_batches.id"), nullable=False),
    Column("actor", String(160), ForeignKey("users.email"), nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    Column("finished_at_ms", BigInteger),
    Column("attempts", Integer, nullable=False),
    Column("claim", String(36)),
    Column("lease_at_ms", BigInteger),
    Column("error", Text),
    Index("runs_claim_order", "status", "created_at_ms"),
)
results = Table(
    "run_evidence", metadata,
    Column("run_id", String(36), ForeignKey("runs.id"), primary_key=True),
    Column("checksum", String(64), nullable=False),
    Column("evidence", JSON, nullable=False),
)
audits = Table(
    "audit_events", metadata,
    Column("id", String(36), primary_key=True),
    Column("actor", String(160), ForeignKey("users.email"), nullable=False),
    Column("action", String(24), nullable=False),
    Column("subject", String(36), nullable=False),
    Column("created_at_ms", BigInteger, nullable=False),
    Index("audit_created", "created_at_ms"),
)
# Append-only kiln reading journal. One row per reading observation:
# "initial" when a log slice is admitted, "commit" after each transaction,
# "restore" when a recovery order rolls a kiln back.
kiln_ledger = Table(
    "kiln_ledger", metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("kiln_account", String(40), nullable=False),
    Column("sequence_number", BigInteger, nullable=False),
    Column("reading", JSON, nullable=False),
    Column("entry_kind", String(12), nullable=False),
    Column("source_kind", String(12), nullable=False),
    Column("source_id", String(36), nullable=False),
    Column("dedupe_key", String(120), nullable=False),
    Column("superseded_at_ms", BigInteger),
    Column("recorded_at_ms", BigInteger, nullable=False),
    UniqueConstraint("dedupe_key", name="kiln_ledger_dedupe"),
    Index("kiln_ledger_account_sequence", "kiln_account", "sequence_number", "id"),
    Index("kiln_ledger_source", "source_kind", "source_id"),
)
# Current reading + version per kiln. The version lets a recovery order detect
# a concurrent posting and refuse to half-apply.
kiln_state = Table(
    "kiln_state", metadata,
    Column("kiln_account", String(40), primary_key=True),
    Column("reading", JSON, nullable=False),
    Column("sequence_number", BigInteger, nullable=False),
    Column("version", BigInteger, nullable=False),
    Column("updated_at_ms", BigInteger, nullable=False),
)
# Materialised transaction log, one row per imported commit. This is the
# structural record used when chasing which kilns a transaction touched.
log_transactions = Table(
    "log_transactions", metadata,
    Column("input_id", String(36), ForeignKey("input_batches.id"), primary_key=True),
    Column("sequence_number", BigInteger, primary_key=True),
    Column("baseline_sequence", BigInteger, nullable=False),
    Column("last_committed", BigInteger, nullable=False),
    Column("kiln_accounts", JSON, nullable=False),
    Column("commit_readings", JSON),
    Column("recorded_at_ms", BigInteger, nullable=False),
    Index("log_transactions_sequence", "sequence_number", "input_id"),
)
# One recovery request: "roll kiln X back to its reading after commit N".
recoveries = Table(
    "recoveries", metadata,
    Column("id", String(36), primary_key=True),
    Column("kiln_account", String(40), nullable=False),
    Column("cutoff_sequence", BigInteger, nullable=False),
    Column("actor", String(160), ForeignKey("users.email"), nullable=False),
    Column("status", String(16), nullable=False),
    Column("reason", Text),
    Column("plan", JSON),
    Column("created_at_ms", BigInteger, nullable=False),
    Column("applied_at_ms", BigInteger),
    Column("attempts", Integer, nullable=False),
    Column("claim", String(36)),
    Column("lease_at_ms", BigInteger),
    Index("recoveries_status_order", "status", "created_at_ms"),
)
# The set of kilns a recovery changed, with the reading it posted for each.
recovery_entries = Table(
    "recovery_entries", metadata,
    Column("recovery_id", String(36), ForeignKey("recoveries.id"), primary_key=True),
    Column("kiln_account", String(40), primary_key=True),
    Column("from_reading", JSON),
    Column("from_sequence", BigInteger),
    Column("to_reading", JSON, nullable=False),
    Column("to_sequence", BigInteger, nullable=False),
    Column("entry_kind", String(12), nullable=False),
    Column("changed", Boolean, nullable=False),
)

