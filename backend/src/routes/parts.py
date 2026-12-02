"""Machine/QC part-number reconciliation endpoints."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.parts import MatchInput, PartLedgerInput, ScoreInput
from src.services import parts


router = APIRouter(prefix="/parts", tags=["Part reconciliation"])

DEFAULT_FIELDS = (
    "part_id", "machine_part_nos", "qc_part_nos", "cycle", "cycle_group", "assignment",
    "features", "measured_seconds", "reading_source", "pending", "pending_reason",
    "conflicting_seconds", "duplicate_slips", "slip_nos", "claimed_slip_nos",
    "predicted_demold_seconds", "error_seconds",
)


def _score_view(row):
    return {
        "id": str(row["id"]),
        "fit_cycles": row["fit_cycles"],
        "parameters": row["parameters"],
        "snapshot": row["snapshot"],
        "created_at": row["created_at"].isoformat(),
    }


def _match_view(row):
    return {
        "id": row["id"], "machine_part_no": row["machine_part_no"],
        "qc_part_no": row["qc_part_no"], "confirmed_by": str(row["confirmed_by"]),
        "confirmed_at": row["confirmed_at"].isoformat(),
    }


def _projection(fields):
    selected = [field.strip() for field in fields.split(",") if field.strip()] if fields else list(DEFAULT_FIELDS)
    unknown = sorted(set(selected) - set(DEFAULT_FIELDS))
    if unknown:
        raise Problem(422, "invalid_fields", f"Unknown part fields: {', '.join(unknown)}.")
    return selected


def _parts_page(resolved, fields, limit, offset):
    selected = _projection(fields)
    page = resolved["parts"][offset:offset + limit]
    return {
        "mode": resolved["mode"],
        "fit_cycles": resolved["fit_cycles"],
        "fit_cycle_groups": resolved["fit_cycle_groups"],
        "holdout_cycle_groups": resolved["holdout_cycle_groups"],
        "withdrawn_holdout_cycles": resolved["withdrawn_holdout_cycles"],
        "unknown_fit_cycles": resolved["unknown_fit_cycles"],
        "groups": resolved["groups"],
        "total": len(resolved["parts"]),
        "offset": offset,
        "items": [{field: part[field] for field in selected} for part in page],
    }


@router.get("")
def list_parts(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    fit_cycles: Annotated[str | None, Query(max_length=2000)] = None,
    fields: Annotated[str | None, Query(max_length=600)] = None,
    _user=Depends(current_user),
):
    """Current grouping, optionally judged against the fit cycles of a pending model."""
    declared = None
    if fit_cycles is not None:
        declared = [cycle.strip() for cycle in fit_cycles.split(",") if cycle.strip()]
    return _parts_page(parts.current(declared), fields, limit, offset)


@router.post("/records", status_code=201)
def ingest(data: PartLedgerInput, user=Depends(require(parts.MATCHER))):
    if not write_allowed(f"parts:{user['id']}", 20):
        raise Problem(429, "parts_limited", "Part ledger quota reached.")
    resolved = parts.ingest_ledger(data, user["id"])
    return _parts_page(resolved, None, 100, 0)


@router.post("/matches", status_code=201)
def confirm(match: MatchInput, user=Depends(require(parts.MATCHER))):
    if not write_allowed(f"parts:{user['id']}", 20):
        raise Problem(429, "parts_limited", "Part ledger quota reached.")
    row, created, resolved = parts.confirm(match, user["id"])
    return {**_parts_page(resolved, None, 100, 0), "match": _match_view(row), "created": created}


@router.post("/scores", status_code=201)
def submit_score(
    data: ScoreInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(parts.SCORER)),
):
    if not write_allowed(f"parts-score:{user['id']}", 20):
        raise Problem(429, "score_limited", "Scoring quota reached.")
    row, created = parts.score(data, user["id"], key)
    return {**_score_view(row), "created": created}


@router.get("/scores")
def list_scores(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return [_score_view(row) for row in parts.list_scores(limit, offset)]


@router.get("/scores/{score_id}")
def read_score(score_id: UUID, _user=Depends(current_user)):
    """Replay a stored score exactly as it was grouped and read at scoring time."""
    return _score_view(parts.read(score_id))
