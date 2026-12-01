from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from src.database import engine
from src.repositories import ledger, recoveries
from src.schemas.jobs import RecoveryCreate
from src.security.access import Actor, actor, can_write


router = APIRouter(prefix="/api", tags=["recoveries"])


@router.get("/kilns")
def kilns(_current: Actor = Depends(actor)):
    """Current reading and version of every kiln in the journal."""
    with engine.connect() as connection:
        states = ledger.states(connection)
    return {"items": [
        {
            "kiln_account": account, "reading": state["reading"],
            "sequence_number": state["sequence_number"], "version": state["version"],
        }
        for account, state in sorted(states.items())
    ]}


@router.get("/kilns/{kiln_account}/journal")
def kiln_journal(kiln_account: str, _current: Actor = Depends(actor)):
    """Full reading journal for one kiln, including superseded rows."""
    with engine.connect() as connection:
        rows = ledger.account_journal(connection, kiln_account)
    return {"kiln_account": kiln_account, "items": [
        {
            "sequence_number": row["sequence_number"],
            "reading": row["reading"],
            "entry_kind": row["entry_kind"],
            "source_kind": row["source_kind"],
            "source_id": row["source_id"],
            "superseded": row["superseded_at_ms"] is not None,
            "recorded_at_ms": row["recorded_at_ms"],
        }
        for row in rows
    ]}


@router.post("/recoveries", status_code=202)
def create(body: RecoveryCreate, current: Actor = Depends(can_write)):
    try:
        return recoveries.request(body.kiln_account, body.cutoff_sequence, current.email)
    except (LookupError, ValueError) as error:
        raise HTTPException(422, str(error)) from error


@router.get("/recoveries", dependencies=[Depends(actor)])
def index(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
    return {"items": recoveries.list_recoveries(limit, offset), "limit": limit, "offset": offset}


@router.get("/recoveries/{recovery_id}", dependencies=[Depends(actor)])
def detail(recovery_id: UUID):
    row = recoveries.get(str(recovery_id))
    if row is None:
        raise HTTPException(404, "Recovery order not found")
    return row


@router.post("/recoveries/{recovery_id}/retry", status_code=202)
def retry(recovery_id: UUID, current: Actor = Depends(can_write)):
    row = recoveries.requeue(str(recovery_id), current.email)
    if row is None:
        raise HTTPException(409, "Only failed recovery orders can be retried")
    return row
