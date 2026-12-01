from math import isfinite
from typing import Annotated

from pydantic import (
    AfterValidator, AliasChoices, BaseModel, ConfigDict, Field, model_validator,
)


Code = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[A-Z0-9][A-Z0-9_-]*$")]


def _finite(value):
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("kiln readings must be finite numbers")
    return value


Reading = Annotated[
    Annotated[float, Field(ge=-1_000_000_000, le=1_000_000_000)]
    | Annotated[int, Field(ge=-1_000_000_000, le=1_000_000_000)],
    AfterValidator(_finite),
]


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Transaction(StrictRecord):
    sequence_number: int = Field(ge=1, le=1_000_000_000)
    last_committed: int = Field(ge=0, le=999_999_999)
    apply_ms: int = Field(ge=1, le=600_000)
    kiln_accounts: list[Code] = Field(min_length=1, max_length=16)
    commit_readings: dict[Code, Reading] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("commit_readings", "readings"),
        description="Kiln reading recorded right after this commit, for every account it touched.",
    )

    @model_validator(mode="after")
    def validate_clock(self):
        if self.last_committed >= self.sequence_number:
            raise ValueError("last_committed must precede sequence_number")
        if len(set(self.kiln_accounts)) != len(self.kiln_accounts):
            raise ValueError("an account can appear only once in a transaction")
        if self.commit_readings and set(self.commit_readings) != set(self.kiln_accounts):
            raise ValueError("commit_readings must cover exactly the kiln accounts of the transaction")
        return self


class Payload(StrictRecord):
    replay_ticket: Code
    baseline_sequence: int = Field(ge=0, le=999_999_999)
    workers: int = Field(ge=1, le=16)
    preserve_commit_order: bool
    window_ms: int = Field(ge=1, le=180_000_000)
    initial_readings: dict[Code, Reading] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("initial_readings", "baseline_readings"),
        description="Reading of each kiln as of the baseline sequence, before the imported slice.",
    )
    transactions: list[Transaction] = Field(min_length=1, max_length=250)

    @model_validator(mode="after")
    def require_contiguous_log(self):
        start = self.baseline_sequence + 1
        expected = list(range(start, start + len(self.transactions)))
        if [tx.sequence_number for tx in self.transactions] != expected:
            raise ValueError("submit a contiguous binary log slice in source order after the baseline")
        return self
