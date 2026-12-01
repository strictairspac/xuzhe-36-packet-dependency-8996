from dataclasses import dataclass, field


@dataclass(frozen=True)
class Commit:
    """One logged transaction and the kilns it touched."""

    sequence_number: int
    kiln_accounts: tuple[str, ...]


@dataclass(frozen=True)
class Observation:
    """One journal row for a kiln at a commit sequence.

    `visible` is False when a later recovery already withdrew the reading.
    """

    sequence_number: int
    reading: float | int
    visible: bool


@dataclass(frozen=True)
class Restore:
    kiln_account: str
    cutoff_sequence: int
    reading: float | int | None
    from_reading: float | int | None
    from_sequence: int | None
    needs_change: bool
    reason: str


@dataclass
class Plan:
    kiln: str
    cutoff_sequence: int
    affected: list[str] = field(default_factory=list)
    targets: dict[str, Restore] = field(default_factory=dict)
    withdrawn: list[int] = field(default_factory=list)


def closure(
    commits: list[Commit],
    journal: dict[str, list[Observation]],
    kiln: str,
    cutoff: int,
) -> Plan:
    """Find every kiln that rolls back with the requested one.

    A transaction is applied as a unit, so rolling `kiln` back past `cutoff`
    also withdraws every still-effective later transaction that touched an
    affected kiln, and each of those transactions drags in the other kilns it
    wrote. The chase continues until no new kiln appears.

    A commit already withdrawn by an earlier recovery no longer drags its
    co-writers in; otherwise every later rollback would keep re-widening.
    """
    if cutoff < 0:
        raise ValueError("cutoff sequence must be zero or greater")

    touches: dict[int, set[str]] = {}
    for commit in commits:
        touches.setdefault(commit.sequence_number, set()).update(commit.kiln_accounts)
    known = {account for commit in commits for account in commit.kiln_accounts} | set(journal)
    if kiln not in known:
        raise LookupError(f"kiln {kiln} has no journal or transaction entries")

    effective: dict[str, set[int]] = {}
    for account in known:
        visible = {item.sequence_number for item in journal.get(account, []) if item.visible}
        recorded = {item.sequence_number for item in journal.get(account, [])}
        structural = {
            sequence for sequence, writers in touches.items() if account in writers
        }
        # A structural commit with no journal row is still in effect; one whose
        # journal rows were all superseded by a restore is not.
        effective[account] = visible | (structural - recorded)

    def in_effect(account: str, sequence: int) -> bool:
        return sequence in effective.get(account, set())

    affected: list[str] = [kiln]
    seen = {kiln}
    withdrawn_sequences: set[int] = set()
    index = 0
    while index < len(affected):
        account = affected[index]
        index += 1
        for sequence in sorted(touches):
            if sequence <= cutoff or account not in touches[sequence]:
                continue
            if not in_effect(account, sequence):
                continue
            withdrawn_sequences.add(sequence)
            for co_writer in sorted(touches[sequence]):
                if co_writer not in seen:
                    seen.add(co_writer)
                    affected.append(co_writer)

    plan = Plan(kiln=kiln, cutoff_sequence=cutoff, affected=affected,
                withdrawn=sorted(withdrawn_sequences))
    for account in affected:
        plan.targets[account] = _restore_for(account, journal.get(account, []), cutoff)
    return plan


def _restore_for(account: str, observations: list[Observation], cutoff: int) -> Restore:
    """Target reading for one kiln: the newest visible reading at or before the cutoff.

    A kiln needs a change when it still carries any later observation. Even if
    that observation's value happens to equal the target, the shared
    transaction that wrote it must be withdrawn uniformly for every kiln it
    touched, so the sequence alone decides whether the ledger moves.
    """
    visible = sorted(
        (item for item in observations if item.visible),
        key=lambda item: item.sequence_number,
    )
    at_or_before = [item for item in visible if item.sequence_number <= cutoff]
    current = visible[-1] if visible else None
    target = at_or_before[-1].reading if at_or_before else None
    needs_change = current is not None and (
        current.sequence_number > cutoff or (target is not None and current.reading != target)
    )
    if not observations:
        reason = "no readings recorded for this kiln; nothing to restore"
    elif target is None:
        reason = "kiln first appears after the cutoff; all its later readings are withdrawn"
    elif needs_change:
        reason = f"rolled back to the reading recorded at sequence {at_or_before[-1].sequence_number}"
    else:
        reason = "already at the cutoff reading; no change needed"
    return Restore(
        kiln_account=account, cutoff_sequence=cutoff, reading=target,
        from_reading=current.reading if current else None,
        from_sequence=current.sequence_number if current else None,
        needs_change=needs_change, reason=reason,
    )
