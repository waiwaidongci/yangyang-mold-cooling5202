-- Machine and QC part ledgers, late match confirmations, recheck slips and frozen scores.

CREATE TABLE part_records (
    namespace text NOT NULL CHECK (namespace IN ('machine','qc')),
    part_no text NOT NULL CHECK (char_length(part_no) BETWEEN 1 AND 48),
    cycle_no text CHECK (cycle_no IS NULL OR char_length(cycle_no) BETWEEN 1 AND 48),
    wall_mm double precision,
    mold_temp_c double precision,
    coolant_lpm double precision,
    hold_bar double precision,
    demold_seconds double precision NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (namespace, part_no),
    CHECK (
        namespace <> 'machine'
        OR (cycle_no IS NOT NULL AND wall_mm IS NOT NULL AND mold_temp_c IS NOT NULL
            AND coolant_lpm IS NOT NULL AND hold_bar IS NOT NULL)
    ),
    CHECK (
        namespace <> 'qc'
        OR (wall_mm IS NULL AND mold_temp_c IS NULL AND coolant_lpm IS NULL AND hold_bar IS NULL)
    )
);

CREATE TABLE part_slips (
    slip_no text NOT NULL CHECK (char_length(slip_no) BETWEEN 1 AND 48),
    namespace text NOT NULL CHECK (namespace IN ('machine','qc')),
    part_no text NOT NULL CHECK (char_length(part_no) BETWEEN 1 AND 48),
    claimed boolean NOT NULL DEFAULT true,
    demold_seconds double precision NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (namespace, slip_no)
);

CREATE TABLE part_matches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    machine_part_no text NOT NULL CHECK (char_length(machine_part_no) BETWEEN 1 AND 48),
    qc_part_no text NOT NULL CHECK (char_length(qc_part_no) BETWEEN 1 AND 48),
    confirmed_by uuid NOT NULL REFERENCES users(id),
    confirmed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (machine_part_no, qc_part_no)
);

CREATE TABLE part_scores (
    id uuid PRIMARY KEY,
    created_by uuid NOT NULL REFERENCES users(id),
    request_key text,
    fit_cycles jsonb CHECK (fit_cycles IS NULL OR jsonb_typeof(fit_cycles) = 'array'),
    parameters jsonb NOT NULL,
    snapshot jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (created_by, request_key)
);

CREATE INDEX part_records_recent ON part_records (recorded_at DESC, namespace, part_no);
CREATE INDEX part_matches_recent ON part_matches (id DESC);
CREATE INDEX part_scores_recent ON part_scores (created_at DESC, id DESC);
