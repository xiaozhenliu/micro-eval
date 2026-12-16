BEGIN TRANSACTION;
CREATE TABLE dimension_drift (
    run_id TEXT NOT NULL,
    configuration_id TEXT NOT NULL,
    dimension TEXT NOT NULL,
    previous_run_id TEXT NOT NULL,
    previous_digest TEXT NOT NULL,
    current_digest TEXT NOT NULL,
    PRIMARY KEY (run_id, configuration_id, dimension)
);
INSERT INTO "dimension_drift" VALUES('run-04','cand','subject','run-03','ssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssss','xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx');
INSERT INTO "dimension_drift" VALUES('run-06','cand','harness','run-05','hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh','yyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyy');
INSERT INTO "dimension_drift" VALUES('run-06','cand','environment','run-05','eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee','zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz');
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
INSERT INTO "meta" VALUES('schema_version','2');
CREATE TABLE run_configuration_dimensions (
    run_id TEXT NOT NULL,
    configuration_id TEXT NOT NULL,
    dimension TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (run_id, configuration_id, dimension),
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);
INSERT INTO "run_configuration_dimensions" VALUES('run-03','base','harness','hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh');
INSERT INTO "run_configuration_dimensions" VALUES('run-03','base','model','mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm');
INSERT INTO "run_configuration_dimensions" VALUES('run-03','base','params','pppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppp');
INSERT INTO "run_configuration_dimensions" VALUES('run-03','base','subject','ssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssss');
INSERT INTO "run_configuration_dimensions" VALUES('run-03','base','environment','eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee');
INSERT INTO "run_configuration_dimensions" VALUES('run-03','cand','harness','hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh');
INSERT INTO "run_configuration_dimensions" VALUES('run-03','cand','model','mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm');
INSERT INTO "run_configuration_dimensions" VALUES('run-03','cand','params','pppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppp');
INSERT INTO "run_configuration_dimensions" VALUES('run-03','cand','subject','ssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssss');
INSERT INTO "run_configuration_dimensions" VALUES('run-03','cand','environment','eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee');
INSERT INTO "run_configuration_dimensions" VALUES('run-04','base','harness','hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh');
INSERT INTO "run_configuration_dimensions" VALUES('run-04','base','model','mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm');
INSERT INTO "run_configuration_dimensions" VALUES('run-04','base','params','pppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppp');
INSERT INTO "run_configuration_dimensions" VALUES('run-04','base','subject','ssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssss');
INSERT INTO "run_configuration_dimensions" VALUES('run-04','base','environment','eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee');
INSERT INTO "run_configuration_dimensions" VALUES('run-04','cand','harness','hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh');
INSERT INTO "run_configuration_dimensions" VALUES('run-04','cand','model','mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm');
INSERT INTO "run_configuration_dimensions" VALUES('run-04','cand','params','pppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppp');
INSERT INTO "run_configuration_dimensions" VALUES('run-04','cand','subject','xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx');
INSERT INTO "run_configuration_dimensions" VALUES('run-04','cand','environment','eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee');
INSERT INTO "run_configuration_dimensions" VALUES('run-05','base','harness','hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh');
INSERT INTO "run_configuration_dimensions" VALUES('run-05','base','model','mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm');
INSERT INTO "run_configuration_dimensions" VALUES('run-05','base','params','pppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppp');
INSERT INTO "run_configuration_dimensions" VALUES('run-05','base','subject','ssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssss');
INSERT INTO "run_configuration_dimensions" VALUES('run-05','base','environment','eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee');
INSERT INTO "run_configuration_dimensions" VALUES('run-05','cand','harness','hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh');
INSERT INTO "run_configuration_dimensions" VALUES('run-05','cand','model','mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm');
INSERT INTO "run_configuration_dimensions" VALUES('run-05','cand','params','pppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppp');
INSERT INTO "run_configuration_dimensions" VALUES('run-05','cand','subject','xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx');
INSERT INTO "run_configuration_dimensions" VALUES('run-05','cand','environment','eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee');
INSERT INTO "run_configuration_dimensions" VALUES('run-06','base','harness','hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh');
INSERT INTO "run_configuration_dimensions" VALUES('run-06','base','model','mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm');
INSERT INTO "run_configuration_dimensions" VALUES('run-06','base','params','pppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppp');
INSERT INTO "run_configuration_dimensions" VALUES('run-06','base','subject','ssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssssss');
INSERT INTO "run_configuration_dimensions" VALUES('run-06','base','environment','eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee');
INSERT INTO "run_configuration_dimensions" VALUES('run-06','cand','harness','yyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyy');
INSERT INTO "run_configuration_dimensions" VALUES('run-06','cand','model','mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm');
INSERT INTO "run_configuration_dimensions" VALUES('run-06','cand','params','pppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppppp');
INSERT INTO "run_configuration_dimensions" VALUES('run-06','cand','subject','xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx');
INSERT INTO "run_configuration_dimensions" VALUES('run-06','cand','environment','zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz');
CREATE TABLE run_configurations (
    run_id TEXT NOT NULL,
    configuration_id TEXT NOT NULL,
    pass_rate REAL,
    mean_latency_ms REAL,
    total_cost_amount REAL,
    n_cells INTEGER DEFAULT 0,
    PRIMARY KEY (run_id, configuration_id),
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);
INSERT INTO "run_configurations" VALUES('run-01','base',0.51,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-01','cand',0.51,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-02','base',0.52,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-02','cand',0.52,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-03','base',0.53,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-03','cand',0.53,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-04','base',0.54,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-04','cand',0.54,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-05','base',0.55,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-05','cand',0.55,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-06','base',0.56,NULL,NULL,2);
INSERT INTO "run_configurations" VALUES('run-06','cand',0.56,NULL,NULL,2);
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    project_name TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    config_hash TEXT,
    output_dir TEXT NOT NULL,
    verdict TEXT,
    confidence TEXT,
    json_path TEXT NOT NULL
);
INSERT INTO "runs" VALUES('run-01','trends-contract','completed','2026-06-01T10:00:00+00:00','2026-06-01T10:00:00+00:00','hash-a','.micro-eval/runs','inconclusive','low','.micro-eval/runs/run-01/run.json');
INSERT INTO "runs" VALUES('run-02','trends-contract','completed','2026-06-02T10:00:00+00:00','2026-06-02T10:00:00+00:00','hash-b','.micro-eval/runs','inconclusive','low','.micro-eval/runs/run-02/run.json');
INSERT INTO "runs" VALUES('run-03','trends-contract','completed','2026-06-03T10:00:00+00:00','2026-06-03T10:00:00+00:00','hash-b','.micro-eval/runs','inconclusive','low','.micro-eval/runs/run-03/run.json');
INSERT INTO "runs" VALUES('run-04','trends-contract','completed','2026-06-04T10:00:00+00:00','2026-06-04T10:00:00+00:00','hash-c','.micro-eval/runs','inconclusive','low','.micro-eval/runs/run-04/run.json');
INSERT INTO "runs" VALUES('run-05','trends-contract','completed','2026-06-05T10:00:00+00:00','2026-06-05T10:00:00+00:00','hash-d','.micro-eval/runs','inconclusive','low','.micro-eval/runs/run-05/run.json');
INSERT INTO "runs" VALUES('run-06','trends-contract','completed','2026-06-06T10:00:00+00:00','2026-06-06T10:00:00+00:00','hash-d','.micro-eval/runs','inconclusive','low','.micro-eval/runs/run-06/run.json');
CREATE INDEX idx_run_config_id ON run_configurations(configuration_id);
CREATE INDEX idx_runs_created ON runs(created_at);
COMMIT;
