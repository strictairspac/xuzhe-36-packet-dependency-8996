from heapq import heapify, heappop, heappush

from .dependencies import Dependency
from .timeline import Apply, Replay


def replay(
    graph: list[Dependency], base: int, workers: int, preserve_commit: bool, *, source_order: bool = True,
) -> Replay:
    free_workers = list(range(1, workers + 1))
    heapify(free_workers)
    executing: list[tuple[int, int]] = []
    applied: dict[int, Apply] = {}
    completed: set[int] = set()
    committed: set[int] = set()
    order: list[int] = []
    pending = list(graph)
    now, frontier = 0, base

    def release(sequence: int):
        item = applied[sequence]
        item.commit_ms = now
        committed.add(sequence)
        order.append(sequence)
        heappush(free_workers, item.worker)

    while pending or executing:
        while free_workers and pending:
            available = []
            choices = pending[:1] if source_order else pending
            for node in choices:
                if node.clock_prefix <= frontier and committed.issuperset(node.resource_edges.values()):
                    available.append(node)
                    break
            if not available:
                break
            node = available[0]
            pending.remove(node)
            sequence = node.transaction.sequence_number
            worker = heappop(free_workers)
            applied[sequence] = Apply(sequence, worker, now, now + node.transaction.apply_ms)
            heappush(executing, (applied[sequence].finish_ms, sequence))

        if not executing:
            raise ValueError("applier has unfinished steps and no work able to complete")
        now = executing[0][0]
        while executing and executing[0][0] == now:
            _, sequence = heappop(executing)
            if preserve_commit:
                completed.add(sequence)
            else:
                release(sequence)

        advancing = completed if preserve_commit else committed
        while frontier + 1 in advancing:
            frontier += 1
            if preserve_commit:
                completed.remove(frontier)
                release(frontier)

    return Replay(applied, order, now)
