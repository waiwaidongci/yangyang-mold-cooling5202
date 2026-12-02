"""Wire machine/QC reconciliation to storage with a single confirmation order.

Every write that can change grouping takes a transaction-level advisory lock
(``PART_RECONCILE_LOCK``).  Match confirmation and scoring therefore serialise:
whichever commits first wins, and the other observes the new state.  A score
snapshot records the grouping and readings that were in force when it was
taken, so reading an older score back never re-derives it from newer data.
"""
from uuid import uuid4

from src.database import pool
from src.domain import partmatch
from src.domain.contract import Parameters
from src.enums import Role
from src.errors import Problem
from src.models import audit, parts
from src.schemas.parts import PartLedgerInput, ScoreInput


PART_RECONCILE_LOCK = 88117
# Ledger capture, match confirmation and scoring are analyst (shop-floor) acts;
# the existing reviewer gate still governs publication of ordinary runs.
MATCHER = Role.ANALYST
SCORER = Role.ANALYST


def _validate_fit_cycles(fit_cycles):
    seen = set()
    for cycle in fit_cycles:
        if cycle in seen:
            raise Problem(422, "duplicate_fit_cycle", f"Fit cycle {cycle!r} is repeated.")
        seen.add(cycle)


def _validate_unique_parts(data):
    for namespace, rows in (("machine", data.machine), ("qc", data.qc)):
        numbers = [row.part_no for row in rows]
        if len(set(numbers)) != len(numbers):
            raise Problem(422, "duplicate_part", f"Part numbers must be unique in the {namespace} ledger.")


def _validate_slips(slips):
    seen = set()
    for slip in slips:
        key = (slip.namespace, slip.slip_no)
        if key in seen:
            raise Problem(422, "duplicate_slip", f"Recheck slip {slip.slip_no!r} is repeated.")
        seen.add(key)


def _lock(conn):
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (PART_RECONCILE_LOCK,))


def _resolve_current(conn, fit_cycles=None):
    return partmatch.resolve(
        parts.machine_records(conn), parts.qc_records(conn),
        parts.matches(conn), parts.slips(conn), fit_cycles=fit_cycles,
    )


def ingest_ledger(data: PartLedgerInput, actor_id):
    """Insert ledger rows and slips, then return the reconciliation they produce."""
    _validate_slips(data.slips)
    _validate_unique_parts(data)
    with pool.connection() as conn:
        _lock(conn)
        for row in data.machine:
            parts.insert_machine(conn, row)
        for row in data.qc:
            parts.insert_qc(conn, row)
        for slip in data.slips:
            parts.insert_slip(conn, slip)
        audit.record(conn, actor_id, "parts.ingested", "part-ledger", {
            "machine": len(data.machine), "qc": len(data.qc), "slips": len(data.slips),
        })
        return _resolve_current(conn)


def confirm(match, actor_id):
    with pool.connection() as conn:
        _lock(conn)
        row, created = parts.confirm_match(conn, match, actor_id)
        if created:
            audit.record(conn, actor_id, "parts.matched", f"part-match:{row['id']}", {
                "machine_part_no": match.machine_part_no, "qc_part_no": match.qc_part_no,
            })
        resolved = _resolve_current(conn)
        return row, created, resolved


def current(fit_cycles=None):
    with pool.connection() as conn:
        return _resolve_current(conn, fit_cycles)


def score(data: ScoreInput, actor_id, key):
    parameters = Parameters.model_validate(data.parameters)
    fit_cycles = None if data.fit_cycles is None else [str(cycle) for cycle in data.fit_cycles]
    if fit_cycles is not None:
        _validate_fit_cycles(fit_cycles)
    with pool.connection() as conn:
        _lock(conn)
        if key is not None:
            # A repeat replays the frozen snapshot even if matches landed since:
            # the old score used the grouping and readings current at its time.
            previous = parts.by_request_key(conn, actor_id, key)
            if previous is not None:
                if previous["fit_cycles"] != fit_cycles \
                        or previous["parameters"] != parameters.model_dump():
                    raise Problem(
                        409, "request_key_conflict", "Use a different idempotency key for this score.",
                    )
                return previous, False
        resolved = _resolve_current(conn, fit_cycles)
        evaluated = partmatch.evaluate(resolved, parameters)
        snapshot = {
            "mode": resolved["mode"],
            "fit_cycles": resolved["fit_cycles"],
            "fit_cycle_groups": resolved["fit_cycle_groups"],
            "holdout_cycle_groups": resolved["holdout_cycle_groups"],
            "withdrawn_holdout_cycles": resolved["withdrawn_holdout_cycles"],
            "unknown_fit_cycles": resolved["unknown_fit_cycles"],
            "groups": resolved["groups"],
            "metrics": evaluated["metrics"],
            "pending_part_ids": evaluated["pending_part_ids"],
            "parameters": evaluated["parameters"],
            "parts": evaluated["parts"],
        }
        row, created = parts.save_score(
            conn, uuid4(), actor_id, key, resolved["fit_cycles"], evaluated["parameters"], snapshot,
        )
        if created:
            audit.record(conn, actor_id, "parts.scored", f"part-score:{row['id']}", {
                "mode": snapshot["mode"], "holdout_mae": snapshot["metrics"]["holdout_mae"],
                "withdrawn_holdout_cycles": snapshot["withdrawn_holdout_cycles"],
            })
        return parts.score(conn, row["id"]), created


def read(score_id):
    with pool.connection() as conn:
        row = parts.score(conn, score_id)
    if row is None:
        raise Problem(404, "score_missing", "Score was not found.")
    return row


def list_scores(limit, offset):
    with pool.connection() as conn:
        return parts.recent_scores(conn, limit, offset)
