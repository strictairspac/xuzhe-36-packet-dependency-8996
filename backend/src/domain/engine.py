from sqlalchemy import Engine

from .dependencies import build
from .inputs import Payload
from .native import verify_log
from .shift_plan import build_plan


def compute(payload: Payload, db: Engine) -> dict:
    graph = build(payload.transactions, payload.baseline_sequence)
    return {
        "replay_ticket": payload.replay_ticket,
        "window_ms": payload.window_ms,
        "preserve_commit_order": payload.preserve_commit_order,
        "dependencies": [entry.render() for entry in graph],
        "cross_check": verify_log(payload, db),
        **build_plan(payload, graph),
    }
