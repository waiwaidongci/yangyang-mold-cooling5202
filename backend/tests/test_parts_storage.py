"""Machine/QC reconciliation tests that run against PostgreSQL when available.

These exercise the persistence contract: confirmation and scoring serialise, a
repeated score request replays the frozen snapshot, and a snapshot read back
after later matches still reflects its original grouping and readings.
"""
import os
from uuid import uuid4

import pytest

psycopg_pool = pytest.importorskip("psycopg_pool")
psycopg = pytest.importorskip("psycopg")

from psycopg.rows import dict_row  # noqa: E402
from psycopg_pool import ConnectionPool  # noqa: E402

DATABASE_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="Set TEST_DATABASE_URL to run storage tests.",
)


@pytest.fixture(scope="module")
def db():
    pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=4, open=True,
                          kwargs={"row_factory": dict_row})
    import src.database as database
    import src.services.parts as service
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(service, "pool", pool)
    monkeypatch.setattr(database, "pool", pool)
    with pool.connection() as conn:
        conn.execute("TRUNCATE part_scores, part_matches, part_slips, part_records")
        conn.execute(
            "INSERT INTO users(id,username,role,password_hash) VALUES (%s,'analyst','analyst','x') "
            "ON CONFLICT(username) DO NOTHING", (uuid4(),),
        )
    yield pool, service
    monkeypatch.undo()
    pool.close()


def actor_id(pool):
    with pool.connection() as conn:
        return conn.execute("SELECT id FROM users WHERE username='analyst'").fetchone()["id"]


def ledger():
    from src.schemas.parts import PartLedgerInput
    return PartLedgerInput.model_validate({
        "machine": [
            {"part_no": "M1", "cycle_no": "A", "wall_mm": 2.0, "mold_temp_c": 50.0,
             "coolant_lpm": 10.0, "hold_bar": 100.0, "demold_seconds": 30.0},
            {"part_no": "M2", "cycle_no": "B", "wall_mm": 3.0, "mold_temp_c": 60.0,
             "coolant_lpm": 12.0, "hold_bar": 110.0, "demold_seconds": 45.0},
            {"part_no": "M3", "cycle_no": "C", "wall_mm": 4.0, "mold_temp_c": 70.0,
             "coolant_lpm": 14.0, "hold_bar": 120.0, "demold_seconds": 60.0},
        ],
        "qc": [{"part_no": "Q2", "cycle_no": None, "demold_seconds": 61.0}],
        "slips": [],
    })


def test_score_replays_frozen_snapshot_after_late_match(db):
    pool, service = db
    actor = actor_id(pool)
    from src.schemas.parts import MatchInput, ScoreInput

    service.ingest_ledger(ledger(), actor)
    service.confirm(MatchInput.model_validate({"machine_part_no": "M1", "qc_part_no": "Q2"}), actor)

    request = ScoreInput.model_validate({"parameters": {"trees": 16}, "fit_cycles": ["A", "B"]})
    first, created = service.score(request, actor, "score-1")
    assert created is True
    frozen = dict(first["snapshot"])
    assert frozen["holdout_cycle_groups"] == ["C"]

    # A late match merges shot C into B, which the pending model already fitted.
    service.confirm(MatchInput.model_validate({"machine_part_no": "M3", "qc_part_no": "Q2"}), actor)
    assert "C" in service.current(["A", "B"])["withdrawn_holdout_cycles"]

    replayed, created_again = service.score(request, actor, "score-1")
    assert created_again is False
    assert dict(replayed["snapshot"]) == frozen
    assert service.read(first["id"])["snapshot"] == frozen
