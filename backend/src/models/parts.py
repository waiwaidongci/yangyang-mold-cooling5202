"""Queries for machine/QC ledgers, match confirmations and frozen scores."""
from psycopg.types.json import Jsonb


def insert_machine(conn, row):
    """A later machine reading supersedes the earlier one for the same part."""
    conn.execute(
        "INSERT INTO part_records(namespace,part_no,cycle_no,wall_mm,mold_temp_c,"
        "coolant_lpm,hold_bar,demold_seconds) VALUES ('machine',%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT(namespace,part_no) DO UPDATE SET cycle_no=EXCLUDED.cycle_no, "
        "wall_mm=EXCLUDED.wall_mm, mold_temp_c=EXCLUDED.mold_temp_c, "
        "coolant_lpm=EXCLUDED.coolant_lpm, hold_bar=EXCLUDED.hold_bar, "
        "demold_seconds=EXCLUDED.demold_seconds, recorded_at=now()",
        (row.part_no, row.cycle_no, row.wall_mm, row.mold_temp_c,
         row.coolant_lpm, row.hold_bar, row.demold_seconds),
    )


def insert_qc(conn, row):
    """A later QC reading is the determined value for the part."""
    conn.execute(
        "INSERT INTO part_records(namespace,part_no,cycle_no,demold_seconds) "
        "VALUES ('qc',%s,%s,%s) ON CONFLICT(namespace,part_no) DO UPDATE SET "
        "cycle_no=COALESCE(EXCLUDED.cycle_no, part_records.cycle_no), "
        "demold_seconds=EXCLUDED.demold_seconds, recorded_at=now()",
        (row.part_no, row.cycle_no, row.demold_seconds),
    )


def machine_records(conn):
    return conn.execute(
        "SELECT part_no, cycle_no, wall_mm, mold_temp_c, coolant_lpm, hold_bar, demold_seconds "
        "FROM part_records WHERE namespace='machine' ORDER BY part_no"
    ).fetchall()


def qc_records(conn):
    return conn.execute(
        "SELECT part_no, cycle_no, demold_seconds, recorded_at FROM part_records "
        "WHERE namespace='qc' ORDER BY part_no"
    ).fetchall()


def insert_slip(conn, slip):
    """Slip numbers are permanent; a re-send refreshes its claim and reading."""
    conn.execute(
        "INSERT INTO part_slips(slip_no,namespace,part_no,claimed,demold_seconds) "
        "VALUES (%s,%s,%s,%s,%s) ON CONFLICT(namespace,slip_no) DO UPDATE SET "
        "part_no=EXCLUDED.part_no, claimed=EXCLUDED.claimed, "
        "demold_seconds=EXCLUDED.demold_seconds, recorded_at=now()",
        (slip.slip_no, slip.namespace, slip.part_no, slip.claimed, slip.demold_seconds),
    )


def slips(conn):
    return conn.execute(
        "SELECT slip_no, namespace, part_no, claimed, demold_seconds "
        "FROM part_slips ORDER BY namespace, slip_no"
    ).fetchall()


def confirm_match(conn, match, actor_id):
    row = conn.execute(
        "INSERT INTO part_matches(machine_part_no,qc_part_no,confirmed_by) "
        "VALUES (%s,%s,%s) ON CONFLICT(machine_part_no,qc_part_no) DO NOTHING "
        "RETURNING id, machine_part_no, qc_part_no, confirmed_by, confirmed_at",
        (match.machine_part_no, match.qc_part_no, actor_id),
    ).fetchone()
    if row is not None:
        return row, True
    return conn.execute(
        "SELECT id, machine_part_no, qc_part_no, confirmed_by, confirmed_at FROM part_matches "
        "WHERE machine_part_no=%s AND qc_part_no=%s",
        (match.machine_part_no, match.qc_part_no),
    ).fetchone(), False


def matches(conn):
    return conn.execute(
        "SELECT machine_part_no, qc_part_no FROM part_matches ORDER BY id"
    ).fetchall()


def save_score(conn, score_id, actor_id, key, fit_cycles, parameters, snapshot):
    created = conn.execute(
        "INSERT INTO part_scores(id,created_by,request_key,fit_cycles,parameters,snapshot) "
        "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(created_by,request_key) DO NOTHING RETURNING id",
        (score_id, actor_id, key, Jsonb(fit_cycles), Jsonb(parameters), Jsonb(snapshot)),
    ).fetchone()
    if created:
        return created, True
    return conn.execute(
        "SELECT id FROM part_scores WHERE created_by=%s AND request_key=%s", (actor_id, key),
    ).fetchone(), False


def by_request_key(conn, actor_id, key):
    return conn.execute(
        "SELECT id, created_by, fit_cycles, parameters, snapshot, created_at "
        "FROM part_scores WHERE created_by=%s AND request_key=%s", (actor_id, key),
    ).fetchone()


def score(conn, score_id):
    return conn.execute(
        "SELECT id, created_by, fit_cycles, parameters, snapshot, created_at "
        "FROM part_scores WHERE id=%s", (score_id,),
    ).fetchone()


def recent_scores(conn, limit, offset):
    return conn.execute(
        "SELECT id, created_by, fit_cycles, parameters, snapshot, created_at "
        "FROM part_scores ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()
