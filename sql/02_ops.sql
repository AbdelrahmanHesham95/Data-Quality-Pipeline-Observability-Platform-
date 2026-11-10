CREATE TABLE IF NOT EXISTS ops.pipeline_runs (
    run_id         text PRIMARY KEY,
    dag_id         text NOT NULL,
    status         text NOT NULL CHECK (status IN ('running', 'success', 'failed')),
    started_at     timestamptz NOT NULL DEFAULT now(),
    finished_at    timestamptz,
    duration_s     numeric,
    rows_extracted integer,
    rows_loaded    integer,
    rows_rejected  integer,
    error_message  text
);

CREATE TABLE IF NOT EXISTS ops.dq_results (
    id            bigserial PRIMARY KEY,
    run_id        text NOT NULL,
    table_name    text NOT NULL,
    check_type    text NOT NULL,
    check_name    text NOT NULL,
    severity      text NOT NULL CHECK (severity IN ('error', 'warning')),
    status        text NOT NULL CHECK (status IN ('passed', 'failed')),
    failed_count  integer NOT NULL DEFAULT 0,
    total_count   integer NOT NULL DEFAULT 0,
    failed_pct    numeric GENERATED ALWAYS AS (
                      CASE WHEN total_count = 0 THEN 0
                           ELSE round(100.0 * failed_count / total_count, 2) END
                  ) STORED,
    threshold_pct numeric,
    checked_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_dq_results_run ON ops.dq_results (run_id);
CREATE INDEX IF NOT EXISTS idx_dq_results_checked ON ops.dq_results (checked_at);

CREATE TABLE IF NOT EXISTS ops.rejected_records (
    id           bigserial PRIMARY KEY,
    run_id       text NOT NULL,
    source_table text NOT NULL,
    record       jsonb NOT NULL,
    failed_check text NOT NULL,
    reason       text NOT NULL,
    rejected_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_rejected_run ON ops.rejected_records (run_id);
