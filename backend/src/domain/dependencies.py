from dataclasses import dataclass

from .inputs import Transaction


@dataclass(frozen=True)
class Dependency:
    transaction: Transaction
    clock_prefix: int
    resource_edges: dict[str, int]

    def render(self) -> dict:
        dependencies = sorted(set(self.resource_edges.values()))
        return {
            "sequence": self.transaction.sequence_number,
            "last_committed": self.transaction.last_committed,
            "clock_prefix": self.clock_prefix,
            "latest_account_writers": self.resource_edges,
            "extra_waits": [sequence for sequence in dependencies if sequence > self.clock_prefix],
        }


def build(transactions: list[Transaction], initial: int) -> list[Dependency]:
    previous_writers: dict[str, int] = {}
    dependencies = []
    for transaction in transactions:
        resources = sorted(transaction.kiln_accounts)
        dependencies.append(Dependency(
            transaction, max(initial, transaction.last_committed),
            {account: previous_writers[account] for account in resources if account in previous_writers},
        ))
        previous_writers.update(dict.fromkeys(resources, transaction.sequence_number))
    return dependencies
