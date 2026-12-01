from .applier import replay
from .dependencies import Dependency
from .inputs import Payload


def build_plan(payload: Payload, graph: list[Dependency]) -> dict:
    base = payload.baseline_sequence
    ordered = payload.preserve_commit_order
    serial = replay(graph, base, 1, ordered)
    prepared = replay(graph, base, payload.workers, ordered)
    dependency_floor = replay(graph, base, len(graph), ordered, source_order=False)
    choices = [
        {"workers": workers, "elapsed_ms": replay(graph, base, workers, ordered).elapsed_ms}
        for workers in range(1, payload.workers + 1)
    ]
    first_fit = next((option["workers"] for option in choices if option["elapsed_ms"] <= payload.window_ms), None)
    return {
        "serial_elapsed_ms": serial.elapsed_ms,
        "dependency_critical_path_ms": dependency_floor.elapsed_ms,
        "parallel": prepared.render(),
        "capacity_options": choices,
        "minimum_tested_workers_meeting_window": first_fit,
        "decision": "window_fits" if first_fit is not None else "reschedule_review",
    }
