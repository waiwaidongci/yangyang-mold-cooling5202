"""Strict input contracts for machine/QC reconciliation."""
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.domain.contract import Parameters


ID_PATTERN = r"^[A-Za-z0-9._-]+$"
Namespace = Literal["machine", "qc"]


class MachineRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    part_no: str = Field(min_length=1, max_length=48, pattern=ID_PATTERN)
    cycle_no: str = Field(min_length=1, max_length=48, pattern=ID_PATTERN)
    wall_mm: float = Field(ge=0.4, le=12)
    mold_temp_c: float = Field(ge=12, le=150)
    coolant_lpm: float = Field(ge=1, le=60)
    hold_bar: float = Field(ge=5, le=240)
    demold_seconds: float = Field(ge=1, le=240)


class QcRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    part_no: str = Field(min_length=1, max_length=48, pattern=ID_PATTERN)
    cycle_no: str | None = Field(None, min_length=1, max_length=48, pattern=ID_PATTERN)
    demold_seconds: float = Field(ge=1, le=240)


class RecheckSlip(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    slip_no: str = Field(min_length=1, max_length=48, pattern=ID_PATTERN)
    namespace: Namespace
    part_no: str = Field(min_length=1, max_length=48, pattern=ID_PATTERN)
    claimed: bool = True
    demold_seconds: float = Field(ge=1, le=240)


class MatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    machine_part_no: str = Field(min_length=1, max_length=48, pattern=ID_PATTERN)
    qc_part_no: str = Field(min_length=1, max_length=48, pattern=ID_PATTERN)


class PartLedgerInput(BaseModel):
    """Bulk load both ledgers and their slips in one idempotent batch."""
    model_config = ConfigDict(extra="forbid")
    machine: list[MachineRecord] = Field(default_factory=list, max_length=5000)
    qc: list[QcRecord] = Field(default_factory=list, max_length=5000)
    slips: list[RecheckSlip] = Field(default_factory=list, max_length=5000)

    @model_validator(mode="after")
    def unique_numbers(self) -> Self:
        for rows, field in ((self.machine, "part_no"), (self.qc, "part_no")):
            seen = [row.part_no for row in rows]
            if len(set(seen)) != len(seen):
                raise ValueError(f"{field} must be unique within each ledger.")
        slips = [(row.namespace, row.slip_no) for row in self.slips]
        if len(set(slips)) != len(slips):
            raise ValueError("Recheck slip numbers must be unique within each namespace.")
        return self


class ScoreInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    parameters: Parameters = Parameters()
    fit_cycles: list[str] | None = Field(default=None, max_length=5000)

    @field_validator("fit_cycles")
    @classmethod
    def clean_cycles(cls, value):
        if value is None:
            return None
        if any(not cycle or len(cycle) > 48 for cycle in value):
            raise ValueError("Cycle labels must be 1..48 characters.")
        return value
