from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    OPERATOR = "operator"
    VIEWER = "viewer"


class Status(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class RecoveryStatus(StrEnum):
    PENDING = "pending"
    APPLYING = "applying"
    APPLIED = "applied"
    # A kiln involved in the order received a new entry between planning and
    # posting. Nothing was written; the whole order is returned for recompute.
    CONFLICT = "conflict"
    FAILED = "failed"


class Action(StrEnum):
    NEW_INPUT = "input.created"
    QUEUE = "run.queued"
    COMPLETE = "run.finished"
    RECOVERY_REQUEST = "recovery.queued"
    RECOVERY_APPLIED = "recovery.applied"
    RECOVERY_CONFLICT = "recovery.conflict"
    RECOVERY_FAILED = "recovery.failed"


class EntryKind(StrEnum):
    INITIAL = "initial"
    COMMIT = "commit"
    RESTORE = "restore"


WRITERS = frozenset({Role.ADMIN, Role.OPERATOR})
LEASE_MS = 60_000
MAX_ATTEMPTS = 3
RECOVERY_ATTEMPTS = 3
# Short pause before a conflicted order is recomputed, so a burst of concurrent
# postings settles instead of the order spinning against a moving ledger.
RECOVERY_BACKOFF_MS = 2_000
