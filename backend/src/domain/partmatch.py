"""Reconcile machine and QC part numbers and score a holdout grouped by mold cycle.

Machine station (机台) and quality inspection (质检) each keep their own part
numbering, so the same physical part can appear under two unrelated labels.
A match (对号) asserts that a machine label and a QC label denote the same
piece.  Matches may arrive late; resolving them merges both the part identities
and the mold cycles (模次) those records claim, because one physical part cannot
come from two shots.

The split unit is the mold cycle, never an individual part: after matching, a
mold cycle joins training or holdout as a whole group, so readings from one shot
never straddle the split.

Recheck slips (复测单) keep their original slip numbers.  If a late match folds
two already-claimed slips into one part, both receipts stay on record but the
part is scored once; when the reported seconds disagree the part waits for the
QC-determined value instead of being scored twice.

If a match links a holdout part to a cycle the model pending scoring already
used for fitting, that entire cycle group leaves the holdout.  The caller
supplies the model's fit cycles; a group is unfit for holdout when any cycle
label inside it was used for fitting.

Resolving is deterministic and stateless, so one confirmation order produces
one grouping.  Concurrency is handled by the persistence layer, which serialises
match confirmation against scoring and stores each score as a snapshot of the
grouping and readings used at that moment.
"""
from __future__ import annotations

import random

import numpy as np
from sklearn.ensemble import ExtraTreesRegressor
from sklearn.metrics import mean_absolute_error

from src.domain.numeric import number


FIELDS = ("wall_mm", "mold_temp_c", "coolant_lpm", "hold_bar")
MACHINE = "machine"
QC = "qc"
TRAIN = "train"
HOLDOUT = "holdout"
UNGROUPED = "ungrouped"
NAMESPACES = (MACHINE, QC)


class _Union:
    """Deterministic union-find; the lexicographically smallest label is the root."""

    def __init__(self):
        self._parent = {}

    def add(self, key):
        self._parent.setdefault(key, key)

    def find(self, key):
        self.add(key)
        root = key
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[key] != key:
            self._parent[key], key = root, self._parent[key]
        return root

    def union(self, left, right):
        root_left, root_right = self.find(left), self.find(right)
        if root_left == root_right:
            return root_left
        if root_right < root_left:
            root_left, root_right = root_right, root_left
        self._parent[root_right] = root_left
        return root_left

    def keys(self):
        return list(self._parent)


def _label(namespace, part_no):
    if namespace not in NAMESPACES:
        raise ValueError(f"Unknown part namespace {namespace!r}; use one of {NAMESPACES}.")
    return f"{namespace}:{part_no}"


def _by_label(records, namespace):
    found = {}
    for record in records:
        label = _label(namespace, record["part_no"])
        if label in found:
            raise ValueError(f"Duplicate {namespace} part number {record['part_no']!r}.")
        found[label] = record
    return found


def _distinct(values):
    return sorted({float(value) for value in values if value is not None})


def _qc_determined(qc_records):
    """Return QC's latest reading, or ``None`` when QC readings contradict.

    QC records may carry ``recorded_at``; the most recent one is QC's current
    determination.  Without timestamps, more than one distinct value is still a
    conflict that must wait for QC.
    """
    rows = [record for record in qc_records if record.get("demold_seconds") is not None]
    if not rows:
        return None, []
    stamped = [record for record in rows if record.get("recorded_at") is not None]
    if stamped:
        latest = max(stamped, key=lambda record: (record["recorded_at"], record["part_no"]))
        conflicts = sorted(set(_distinct(record["demold_seconds"] for record in rows))
                           - {float(latest["demold_seconds"])})
        return float(latest["demold_seconds"]), conflicts
    values = _distinct(record["demold_seconds"] for record in rows)
    if len(values) == 1:
        return values[0], []
    return None, values


def _resolve_reading(machine_record, qc_records, claimed_slips):
    """Pick the value scored for one part, or hold it for the QC-determined value."""
    qc_value, qc_conflicts = _qc_determined(qc_records)
    slip_values = _distinct(slip.get("demold_seconds") for slip in claimed_slips)
    machine_values = _distinct([machine_record.get("demold_seconds")] if machine_record else [])

    if qc_value is not None:
        # QC has determined the value; other readings are superseded, not averaged.
        conflicts = sorted((set(slip_values) | set(machine_values) | set(qc_conflicts))
                           - {qc_value})
        return qc_value, "qc", False, None, conflicts
    if qc_conflicts:
        return None, "pending", True, "conflicting_qc_readings", qc_conflicts
    if len(slip_values) > 1:
        # Two claimed recheck slips disagree; wait for the QC-determined value.
        return None, "pending", True, "conflicting_slip_readings", slip_values
    if slip_values:
        return slip_values[0], "slip", False, None, []
    if machine_values:
        return machine_values[0], "machine", False, None, []
    return None, "pending", True, "missing_reading", []


def resolve(machine_records, qc_records, matches, slips,
            fit_cycles=None, test_size=0.27, seed=71):
    """Return the current identity, cycle grouping, split and reading resolution.

    ``fit_cycles`` is the set of cycle labels the model pending scoring used
    for fitting, or ``None`` to ask for a fresh deterministic grouped split.
    """
    identity, cycles, label_cycle = _Union(), _Union(), {}

    machine_by_label = _by_label(machine_records, MACHINE)
    qc_by_label = _by_label(qc_records, QC)
    slip_by_label = {}
    for slip in slips:
        # A recheck slip is itself a record of the part under its own ledger's
        # numbering; it keeps identity even before the ledger row arrives.
        label = _label(slip["namespace"], slip["part_no"])
        slip_by_label.setdefault(label, []).append(slip)
        identity.add(label)

    for label, record in machine_by_label.items():
        identity.add(label)
        label_cycle[label] = record["cycle_no"]
        cycles.add(record["cycle_no"])
    for label, record in qc_by_label.items():
        identity.add(label)
        if record.get("cycle_no") is not None:
            label_cycle[label] = record["cycle_no"]
            cycles.add(record["cycle_no"])

    for match in matches:
        machine_label = _label(MACHINE, match["machine_part_no"])
        qc_label = _label(QC, match["qc_part_no"])
        identity.add(machine_label)
        identity.add(qc_label)
        identity.union(machine_label, qc_label)

    members = {}
    for label in identity.keys():
        members.setdefault(identity.find(label), []).append(label)

    # One physical part cannot belong to two shots: every cycle claimed inside
    # one identity component denotes the same mold cycle.
    for labels in members.values():
        claimed = sorted({label_cycle[label] for label in labels if label in label_cycle})
        for cycle in claimed[1:]:
            cycles.union(claimed[0], cycle)

    cycle_members = {}
    for cycle in cycles.keys():
        cycle_members.setdefault(cycles.find(cycle), []).append(cycle)
    cycle_members = {root: sorted(group) for root, group in cycle_members.items()}

    groups = sorted(cycle_members)
    declared = None if fit_cycles is None else {str(cycle) for cycle in fit_cycles}
    if declared is None:
        # Parts still missing their shot stay out of both sides; every resolved
        # cycle group is otherwise split as a whole.
        if len(groups) >= 2:
            count = min(len(groups) - 1, max(1, round(len(groups) * test_size)))
            holdout_groups = set(random.Random(seed).sample(groups, count))
        else:
            holdout_groups = set()
        fit_groups = set(groups) - holdout_groups
        withdrawn, unknown = [], []
        mode = "fresh"
    else:
        fit_groups = {group for group in groups if declared & set(cycle_members[group])}
        holdout_groups = set(groups) - fit_groups
        withdrawn = sorted(
            cycle for group in fit_groups for cycle in cycle_members[group]
            if cycle not in declared
        )
        known = {cycle for group in cycle_members.values() for cycle in group}
        unknown = sorted(declared - known)
        mode = "declared"

    parts = []
    for root, labels in sorted(members.items()):
        machine_labels = sorted(label for label in labels if label.startswith(f"{MACHINE}:"))
        qc_labels = sorted(label for label in labels if label.startswith(f"{QC}:"))
        claimed = sorted({label_cycle[label] for label in labels if label in label_cycle})
        cycle = cycles.find(claimed[0]) if claimed else None
        group = cycle_members.get(cycle, []) if cycle else []

        machine_record = machine_by_label.get(machine_labels[0]) if machine_labels else None
        qc_part_records = [qc_by_label[label] for label in qc_labels if label in qc_by_label]
        features = (
            {field: number(machine_record[field]) for field in FIELDS}
            if machine_record is not None else None
        )

        slip_rows = [slip for label in labels for slip in slip_by_label.get(label, [])]
        claimed_slips = [slip for slip in slip_rows if slip.get("claimed")]
        slip_nos = sorted({slip["slip_no"] for slip in slip_rows})
        claimed_nos = sorted({slip["slip_no"] for slip in claimed_slips})
        measured, source, pending, reason, conflicts = _resolve_reading(
            machine_record, qc_part_records, claimed_slips,
        )

        if cycle is None:
            assignment = UNGROUPED
        elif cycle in fit_groups:
            assignment = TRAIN
        elif cycle in holdout_groups:
            assignment = HOLDOUT
        else:  # defensive: every resolved group is on exactly one side
            assignment = UNGROUPED

        parts.append({
            "part_id": root,
            "machine_part_nos": [label.split(":", 1)[1] for label in machine_labels],
            "qc_part_nos": [label.split(":", 1)[1] for label in qc_labels],
            "cycle": cycle,
            "cycle_group": group,
            "assignment": assignment,
            "features": features,
            "measured_seconds": measured,
            "reading_source": source,
            "pending": pending,
            "pending_reason": reason,
            "conflicting_seconds": conflicts,
            "duplicate_slips": len(claimed_nos) >= 2,
            "scored_once": True,
            "slips": [
                {
                    "slip_no": slip["slip_no"],
                    "namespace": slip["namespace"],
                    "part_no": slip["part_no"],
                    "claimed": bool(slip.get("claimed")),
                    "demold_seconds": None if slip.get("demold_seconds") is None
                    else number(slip["demold_seconds"]),
                }
                for slip in sorted(slip_rows, key=lambda slip: (slip["namespace"], slip["slip_no"]))
            ],
            "slip_nos": slip_nos,
            "claimed_slip_nos": claimed_nos,
            "predicted_demold_seconds": None,
            "error_seconds": None,
        })

    # The central promise: no mold cycle may straddle training and holdout.
    seen = {}
    for part in parts:
        if part["cycle"] is None:
            continue
        if seen.setdefault(part["cycle"], part["assignment"]) != part["assignment"]:
            raise ValueError("A mold cycle would straddle training and holdout.")

    return {
        "mode": mode,
        "fit_cycles": None if declared is None else sorted(declared),
        "fit_cycle_groups": sorted(fit_groups),
        "holdout_cycle_groups": sorted(holdout_groups),
        "withdrawn_holdout_cycles": withdrawn,
        "unknown_fit_cycles": unknown,
        "groups": [
            {
                "cycles": cycle_members[group],
                "assignment": (
                    TRAIN if group in fit_groups
                    else HOLDOUT if group in holdout_groups
                    else UNGROUPED
                ),
                "withdrawn_from_holdout": bool(declared and set(cycle_members[group]) - declared),
            }
            for group in groups
        ],
        "parts": parts,
    }


def evaluate(resolved, parameters):
    """Fit on training parts and score each holdout part exactly once."""
    parts = resolved["parts"]
    training = [
        part for part in parts
        if part["assignment"] == TRAIN
        and part["features"] is not None
        and not part["pending"]
    ]
    holdout = [
        part for part in parts
        if part["assignment"] == HOLDOUT and part["features"] is not None
    ]
    scored = [part for part in holdout if not part["pending"]]
    waiting = [part for part in holdout if part["pending"]]

    mae = None
    if training and scored:
        probes = np.asarray(
            [[part["features"][field] for field in FIELDS] for part in training], dtype=float,
        )
        targets = np.asarray([part["measured_seconds"] for part in training], dtype=float)
        trees = ExtraTreesRegressor(
            n_estimators=parameters.trees, max_features=1.0, min_samples_leaf=2,
            random_state=51, n_jobs=1,
        )
        trees.fit(probes, targets)
        holdout_probes = np.asarray(
            [[part["features"][field] for field in FIELDS] for part in scored], dtype=float,
        )
        predicted = trees.predict(holdout_probes)
        for part, value in zip(scored, predicted):
            part["predicted_demold_seconds"] = number(value)
            part["error_seconds"] = number(abs(float(value) - part["measured_seconds"]))
        mae = number(mean_absolute_error(
            [part["measured_seconds"] for part in scored], predicted,
        ))

    return {
        "metrics": {
            "holdout_mae": mae,
            "training_parts": len(training),
            "scored_parts": len(scored),
            "pending_parts": len(waiting),
            "duplicate_slip_parts": sum(part["duplicate_slips"] for part in parts),
            "fit_cycle_groups": len(resolved["fit_cycle_groups"]),
            "holdout_cycle_groups": len(resolved["holdout_cycle_groups"]),
        },
        "pending_part_ids": sorted(part["part_id"] for part in waiting),
        "parameters": {"trees": parameters.trees},
        "parts": parts,
    }
