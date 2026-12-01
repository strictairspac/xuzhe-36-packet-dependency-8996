from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator


Code = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[A-Z0-9][A-Z0-9_-]*$")]


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Transaction(StrictRecord):
    sequence_number: int = Field(ge=1, le=1_000_000_000)
    last_committed: int = Field(ge=0, le=999_999_999)
    apply_ms: int = Field(ge=1, le=600_000)
    kiln_accounts: list[Code] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def validate_clock(self):
        if self.last_committed >= self.sequence_number:
            raise ValueError("last_committed must precede sequence_number")
        if len(set(self.kiln_accounts)) != len(self.kiln_accounts):
            raise ValueError("an account can appear only once in a transaction")
        return self


class Payload(StrictRecord):
    replay_ticket: Code
    baseline_sequence: int = Field(ge=0, le=999_999_999)
    workers: int = Field(ge=1, le=16)
    preserve_commit_order: bool
    window_ms: int = Field(ge=1, le=180_000_000)
    transactions: list[Transaction] = Field(min_length=1, max_length=250)

    @model_validator(mode="after")
    def require_contiguous_log(self):
        start = self.baseline_sequence + 1
        expected = list(range(start, start + len(self.transactions)))
        if [tx.sequence_number for tx in self.transactions] != expected:
            raise ValueError("submit a contiguous binary log slice in source order after the baseline")
        return self
