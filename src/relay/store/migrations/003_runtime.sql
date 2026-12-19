-- Relay run store, schema version 3.
-- Which agent runtime produced each run, as "<name> <version>" (for example "opencode 2.6.4"),
-- so measurement results say what ran them. NULL for runs recorded before this column.

ALTER TABLE packet_runs ADD COLUMN runtime TEXT;
