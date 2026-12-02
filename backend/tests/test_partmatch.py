"""Domain tests for machine/QC reconciliation and grouped holdout scoring."""
import json

from src.domain import partmatch
from src.domain.contract import Parameters


def machine(part_no, cycle_no, demold_seconds, wall_mm=2.0):
    return {
        "part_no": part_no, "cycle_no": cycle_no, "wall_mm": wall_mm,
        "mold_temp_c": 50.0, "coolant_lpm": 10.0, "hold_bar": 100.0,
        "demold_seconds": demold_seconds,
    }


def qc(part_no, demold_seconds, cycle_no=None):
    return {"part_no": part_no, "cycle_no": cycle_no, "demold_seconds": demold_seconds}


def match(machine_part_no, qc_part_no):
    return {"machine_part_no": machine_part_no, "qc_part_no": qc_part_no}


def slip(slip_no, namespace, part_no, demold_seconds, claimed=True):
    return {"slip_no": slip_no, "namespace": namespace, "part_no": part_no,
            "claimed": claimed, "demold_seconds": demold_seconds}


def part_by(resolved, machine_part_no):
    return next(
        part for part in resolved["parts"] if machine_part_no in part["machine_part_nos"]
    )


def test_matches_merge_identity_and_cycles():
    resolved = partmatch.resolve(
        [machine("M1", "A", 30), machine("M2", "B", 45)],
        [qc("Q1", 31, "A"), qc("Q2", 46, "B")],
        [match("M1", "Q1"), match("M2", "Q2"), match("M2", "Q1")],
        [],
    )
    merged = part_by(resolved, "M1")
    assert merged["machine_part_nos"] == ["M1", "M2"]
    assert merged["qc_part_nos"] == ["Q1", "Q2"]
    assert merged["cycle_group"] == ["A", "B"]
    assert merged["machine_part_nos"] == part_by(resolved, "M2")["machine_part_nos"]


def test_mold_cycle_never_splits_between_train_and_holdout():
    rows = [machine(f"M{i}", f"C{i // 2}", 20 + i, wall_mm=1 + i / 10) for i in range(12)]
    resolved = partmatch.resolve(rows, [], [], [])
    by_cycle = {}
    for part in resolved["parts"]:
        by_cycle.setdefault(part["cycle"], set()).add(part["assignment"])
    assert all(len(sides) == 1 for sides in by_cycle.values())
    assert resolved["holdout_cycle_groups"]
    assert not set(resolved["fit_cycle_groups"]) & set(resolved["holdout_cycle_groups"])


def test_duplicate_claimed_slips_stay_on_original_numbers_and_score_once():
    resolved = partmatch.resolve(
        [machine("M1", "A", 30)],
        [qc("Q1", 30, "A")],
        [match("M1", "Q1")],
        [slip("R1", "machine", "M1", 30), slip("R2", "qc", "Q1", 30)],
    )
    part = part_by(resolved, "M1")
    assert part["claimed_slip_nos"] == ["R1", "R2"]
    assert part["duplicate_slips"] is True
    assert part["scored_once"] is True
    assert part["pending"] is False
    assert part["measured_seconds"] == 30


def test_disagreeing_slip_seconds_wait_for_qc_value():
    slips = [slip("R1", "machine", "M1", 30), slip("R2", "qc", "Q1", 34)]
    resolved = partmatch.resolve(
        [machine("M1", "A", 30)], [qc("Q1", 30, "A")], [match("M1", "Q1")], slips,
    )
    part = part_by(resolved, "M1")
    # An explicit QC reading outranks the disputed slip readings.
    assert part["measured_seconds"] == 30
    assert part["reading_source"] == "qc"
    assert part["conflicting_seconds"] == [34]

    unresolved = partmatch.resolve(
        [machine("M1", "A", 30)], [], [match("M1", "Q1")], slips,
    )
    waiting = part_by(unresolved, "M1")
    assert waiting["pending"] is True
    assert waiting["pending_reason"] == "conflicting_slip_readings"
    assert waiting["measured_seconds"] is None
    assert waiting["conflicting_seconds"] == [30, 34]
    assert waiting["scored_once"] is True


def test_match_from_holdout_into_fit_cycle_withdraws_whole_group():
    machine_rows = [machine("M1", "A", 30), machine("M2", "B", 45), machine("M3", "C", 60)]
    matches = [match("M2", "Q1"), match("M3", "Q2"), match("M3", "Q1")]  # late: B and C merge
    resolved = partmatch.resolve(
        machine_rows, [qc("Q1", 45, "B"), qc("Q2", 60, "C")], matches, [],
        fit_cycles=["A", "B"],
    )
    group = part_by(resolved, "M3")
    assert group["cycle_group"] == ["B", "C"]
    assert group["assignment"] == partmatch.TRAIN
    assert resolved["withdrawn_holdout_cycles"] == ["C"]
    assert resolved["holdout_cycle_groups"] == []
    assert {part["assignment"] for part in resolved["parts"]} == {partmatch.TRAIN}


def test_evaluate_scores_holdout_once_and_waits_on_pending():
    rows = [machine(f"M{i}", f"C{i // 2}", 20 + i, wall_mm=1 + i / 10) for i in range(12)]
    resolved = partmatch.resolve(rows, [], [], [])
    evaluated = partmatch.evaluate(resolved, Parameters(trees=16))
    scored = [part for part in evaluated["parts"] if part["assignment"] == partmatch.HOLDOUT]
    assert scored
    assert all(part["predicted_demold_seconds"] is not None for part in scored)
    assert evaluated["metrics"]["scored_parts"] == len(scored)
    assert evaluated["metrics"]["holdout_mae"] is not None
    json.dumps(evaluated, allow_nan=False)


def test_slip_alone_records_part_identity():
    resolved = partmatch.resolve([machine("M1", "A", 30)], [], [], [slip("R1", "qc", "Q9", 33)])
    slips_only = [part for part in resolved["parts"] if part["qc_part_nos"] == ["Q9"]]
    assert len(slips_only) == 1
    assert slips_only[0]["measured_seconds"] == 33
    assert slips_only[0]["reading_source"] == "slip"
