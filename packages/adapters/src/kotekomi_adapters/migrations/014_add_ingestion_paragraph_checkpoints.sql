CREATE TABLE IF NOT EXISTS ingestion_paragraph_checkpoints (
  ingestion_run_id TEXT NOT NULL REFERENCES ingestion_runs(id),
  ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
  paragraph_node_id TEXT NOT NULL REFERENCES document_nodes(id),
  receipt_id TEXT NOT NULL,
  receipt_sha256 TEXT NOT NULL CHECK (length(receipt_sha256) = 64),
  PRIMARY KEY (ingestion_run_id, ordinal),
  UNIQUE (ingestion_run_id, paragraph_node_id)
);

CREATE TRIGGER IF NOT EXISTS immutable_ingestion_paragraph_checkpoint_update
  BEFORE UPDATE ON ingestion_paragraph_checkpoints
  BEGIN SELECT RAISE(ABORT, 'ingestion paragraph checkpoints are immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_ingestion_paragraph_checkpoint_delete
  BEFORE DELETE ON ingestion_paragraph_checkpoints
  BEGIN SELECT RAISE(ABORT, 'ingestion paragraph checkpoints are immutable'); END;
