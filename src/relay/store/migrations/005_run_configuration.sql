-- Relay run store, schema version 5.
-- How each run was configured.
-- `routed` (models from .relay/models.yaml) or `fixed` (--model), and whether the
-- cascade was on; NULL for runs recorded before Relay kept it.

ALTER TABLE packet_runs ADD COLUMN model_source TEXT CHECK (model_source IN ('routed', 'fixed'));
ALTER TABLE packet_runs ADD COLUMN cascade      INTEGER CHECK (cascade IN (0, 1));
