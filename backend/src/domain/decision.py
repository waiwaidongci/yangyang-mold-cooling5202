"""Handoff criterion for 模具脱模等待时长预估."""


RULE = {"metric": 'holdout_mae', "operator": '<=', "threshold": 8,
        "success_action": 'stage_demold_cycle_slots', "fallback_action": 'remeasure_thick_wall_tooling'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
