ALTER TABLE ingestion_paragraph_checkpoints
  ADD COLUMN graph_delta_sha256 TEXT
  CHECK (graph_delta_sha256 IS NULL OR
    (length(graph_delta_sha256) = 64 AND graph_delta_sha256 NOT GLOB '*[^0-9a-f]*'));
