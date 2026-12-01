from dataclasses import dataclass


@dataclass
class Apply:
    sequence: int
    worker: int
    start_ms: int
    finish_ms: int
    commit_ms: int | None = None

    def render(self) -> dict:
        return {
            "sequence": self.sequence, "worker": self.worker,
            "start_ms": self.start_ms, "finish_ms": self.finish_ms,
            "commit_ms": self.commit_ms, "ordered_commit_wait_ms": self.commit_ms - self.finish_ms,
        }


@dataclass
class Replay:
    applies: dict[int, Apply]
    commit_order: list[int]
    elapsed_ms: int

    def render(self) -> dict:
        return {
            "elapsed_ms": self.elapsed_ms,
            "ordered_commit_wait_ms": sum(item.commit_ms - item.finish_ms for item in self.applies.values()),
            "commit_order": self.commit_order,
            "transactions": [self.applies[index].render() for index in sorted(self.applies)],
        }
