"""Domain tests for the reading journal and recovery closure (no database)."""

from src.domain.recovery import Commit, Observation, closure


def journal(*entries):
    """Build a journal map from (kiln, sequence, reading) triples."""
    result: dict[str, list[Observation]] = {}
    for kiln, sequence, reading in entries:
        result.setdefault(kiln, []).append(Observation(sequence, reading, True))
    for rows in result.values():
        rows.sort(key=lambda item: item.sequence_number)
    return result


COMMITS = [
    Commit(101, ("KILN-5",)),
    Commit(102, ("KILN-7",)),
    Commit(103, ("KILN-9",)),
    Commit(104, ("KILN-7",)),
    Commit(105, ("KILN-5", "KILN-9")),
    Commit(106, ("KILN-7",)),
]


def sample_journal():
    return journal(
        ("KILN-5", 100, 1180), ("KILN-5", 101, 1184), ("KILN-5", 105, 1188),
        ("KILN-7", 100, 1190), ("KILN-7", 102, 1195), ("KILN-7", 104, 1199),
        ("KILN-7", 106, 1204),
        ("KILN-9", 100, 1200), ("KILN-9", 103, 1206), ("KILN-9", 105, 1211),
    )


def test_single_kiln_rolls_back_to_its_cutoff_reading():
    plan = closure(COMMITS, sample_journal(), "KILN-7", 102)
    assert plan.affected == ["KILN-7"]
    assert plan.withdrawn == [104, 106]
    target = plan.targets["KILN-7"]
    assert target.reading == 1195
    assert target.from_reading == 1204
    assert target.needs_change is True


def test_shared_transaction_drags_in_co_writer():
    # Rolling KILN-5 back past 101 withdraws 105, which also wrote KILN-9.
    plan = closure(COMMITS, sample_journal(), "KILN-5", 101)
    assert plan.affected == ["KILN-5", "KILN-9"]
    assert plan.targets["KILN-5"].reading == 1184
    assert plan.targets["KILN-9"].reading == 1200


def test_chase_continues_through_kiln_introduced_by_co_writer():
    # KILN-9 is pulled in through 105; its own later write at 103 is not later
    # than the cutoff chain for KILN-5, but everything after 101 on KILN-9 is
    # withdrawn because it arrived with the shared transaction.
    plan = closure(COMMITS, sample_journal(), "KILN-5", 101)
    assert plan.withdrawn == [103, 105]


def test_already_at_cutoff_needs_no_change():
    plan = closure(COMMITS, sample_journal(), "KILN-7", 102)
    journal_after = sample_journal()
    plan2 = closure(COMMITS, journal_after, "KILN-7", 106)
    assert plan2.targets["KILN-7"].needs_change is False
    assert plan.targets["KILN-7"].needs_change is True


def test_withdrawn_commit_no_longer_drags_co_writers():
    # KILN-9 pulled in via 105, then 105 withdrawn; a second order on KILN-9
    # must not widen again by re-chasing the withdrawn shared commit.
    rows = sample_journal()
    rows["KILN-5"] = [Observation(100, 1180, True), Observation(101, 1184, True)]
    rows["KILN-9"] = [
        Observation(100, 1200, True),
        Observation(103, 1206, True),
        Observation(105, 1206, False),
    ]
    plan = closure(COMMITS, rows, "KILN-9", 103)
    assert plan.affected == ["KILN-9"]
    assert plan.withdrawn == []


def test_unknown_kiln_rejected():
    try:
        closure(COMMITS, sample_journal(), "KILN-X", 100)
    except LookupError:
        return
    raise AssertionError("expected LookupError")


def test_negative_cutoff_rejected():
    try:
        closure(COMMITS, sample_journal(), "KILN-7", -1)
    except ValueError:
        return
    raise AssertionError("expected ValueError")
