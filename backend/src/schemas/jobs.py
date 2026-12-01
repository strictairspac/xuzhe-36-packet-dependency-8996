from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.domain.inputs import Code, Payload


class BatchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=100)
    data: Payload


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_id: UUID


class RecoveryCreate(BaseModel):
    """A mistaken entry is undone by naming the kiln and the commit to keep.

    The kiln is rolled back to the reading it carried right after `cutoff_sequence`.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kiln_account: Code
    cutoff_sequence: int = Field(ge=0, le=999_999_999)
