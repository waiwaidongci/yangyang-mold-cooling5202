"""HTTP wiring tests with the storage and quota boundaries stubbed out."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.app import app
from src.principal import current_user
from src.routes import parts as part_routes
from src.services import parts as part_service


USER = {"id": uuid4(), "username": "analyst", "role": "analyst", "password_hash": "x"}


@pytest.fixture()
def client(monkeypatch):
    app.dependency_overrides[current_user] = lambda: USER
    monkeypatch.setattr(part_routes, "write_allowed", lambda *args, **kwargs: True)
    monkeypatch.setattr(part_service, "current", lambda fit_cycles=None: {
        "mode": "declared", "fit_cycles": fit_cycles,
        "fit_cycle_groups": ["A"], "holdout_cycle_groups": ["B"],
        "withdrawn_holdout_cycles": [], "unknown_fit_cycles": [],
        "groups": [{"cycles": ["A"], "assignment": "train", "withdrawn_from_holdout": False}],
        "parts": [{
            "part_id": "machine:M1", "machine_part_nos": ["M1"], "qc_part_nos": ["Q1"],
            "cycle": "A", "cycle_group": ["A"], "assignment": "train",
            "features": {"wall_mm": 2.0, "mold_temp_c": 50.0,
                         "coolant_lpm": 10.0, "hold_bar": 100.0},
            "measured_seconds": 30.0, "reading_source": "qc", "pending": False,
            "pending_reason": None, "conflicting_seconds": [],
            "duplicate_slips": False, "slip_nos": ["R1"], "claimed_slip_nos": ["R1"],
            "slips": [], "scored_once": True,
            "predicted_demold_seconds": None, "error_seconds": None,
        }],
    })
    yield TestClient(app)
    app.dependency_overrides.pop(current_user, None)


def test_parts_read_projects_fields_and_forwards_fit_cycles(client):
    response = client.get("/api/parts", params={"fields": "part_id,assignment", "fit_cycles": "A"})
    assert response.status_code == 200
    body = response.json()
    assert body["items"] == [{"part_id": "machine:M1", "assignment": "train"}]
    assert body["fit_cycle_groups"] == ["A"]


def test_unknown_field_is_rejected(client):
    response = client.get("/api/parts", params={"fields": "part_id,secret"})
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_fields"


def test_match_confirmation_returns_current_grouping(client, monkeypatch):
    monkeypatch.setattr(part_service, "confirm", lambda match, actor: (
        {"id": 1, "machine_part_no": "M1", "qc_part_no": "Q1",
         "confirmed_by": uuid4(), "confirmed_at": _When()},
        True, part_service.current(),
    ))
    response = client.post("/api/parts/matches",
                           json={"machine_part_no": "M1", "qc_part_no": "Q1"})
    assert response.status_code == 201
    assert response.json()["created"] is True


def test_score_response_is_json_safe(client, monkeypatch):
    score_id = uuid4()

    class Stub:
        def __getitem__(self, key):
            return {
                "id": score_id, "fit_cycles": ["A"], "parameters": {"trees": 64},
                "snapshot": {"mode": "declared"}, "created_at": _When(),
            }[key]

    monkeypatch.setattr(part_service, "score", lambda data, actor, key: (Stub(), True))
    response = client.post("/api/parts/scores", json={"fit_cycles": ["A"]})
    assert response.status_code == 201
    assert response.json()["id"] == str(score_id)
    assert response.json()["created_at"] == "2026-12-02T00:00:00+00:00"


class _When:
    def isoformat(self):
        return "2026-12-02T00:00:00+00:00"
