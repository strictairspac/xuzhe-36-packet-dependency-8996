import logging

from src.database import engine
from src.domain.engine import compute
from src.domain.inputs import Payload
from src.encoding import canonical
from src.repositories.runs import claim_next, finish
from src.repositories.recoveries import apply, claim_next as claim_recovery


logger = logging.getLogger(__name__)


def execute_next() -> bool:
    """Run one queued job, preferring a queued recovery order over new runs.

    Recovery is admitted before the replay calculation so a pending rollback
    is settled before more log slices are posted on top of it.
    """
    order = claim_recovery()
    if order is not None:
        try:
            apply(order)
        except Exception:
            logger.exception("Recovery %s failed to apply", order["id"])
            _mark_recovery_failed(order["id"])
        return True

    claimed = claim_next()
    if claimed is None:
        return False
    run_id, claim, actor, payload = claimed
    try:
        evidence = compute(Payload.model_validate(payload), engine)
        canonical(evidence)
    except Exception:
        logger.exception("Domain calculation failed for run %s", run_id)
        finish(run_id, claim, actor, error="Business calculation failed. See worker logs.")
    else:
        if not finish(run_id, claim, actor, evidence=evidence):
            logger.warning("Ignoring result for expired claim on %s", run_id)
    return True


def _mark_recovery_failed(recovery_id: str) -> None:
    from src.constants import RecoveryStatus
    from src.models import recoveries
    from src.repositories.audit import record
    from sqlalchemy import select

    with engine.begin() as connection:
        row = connection.execute(
            select(recoveries.c.actor).where(recoveries.c.id == recovery_id)
        ).mappings().first()
        if row is None:
            return
        connection.execute(recoveries.update().where(recoveries.c.id == recovery_id).values(
            status=RecoveryStatus.FAILED, claim=None, lease_at_ms=None,
            reason="Recovery application raised an unexpected error. See worker logs.",
        ))
        record(connection, row["actor"], "recovery.failed", recovery_id)
