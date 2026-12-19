-- Relay run store, schema version 4.
-- Every token kind an attempt used, not only input and output: reasoning, and the cache
-- reads and writes that dominate a cache-heavy model's cost. NULL for attempts recorded
-- before this version (those kinds were not kept).

ALTER TABLE attempts ADD COLUMN reasoning_tokens   INTEGER CHECK (reasoning_tokens >= 0);
ALTER TABLE attempts ADD COLUMN cache_read_tokens  INTEGER CHECK (cache_read_tokens >= 0);
ALTER TABLE attempts ADD COLUMN cache_write_tokens INTEGER CHECK (cache_write_tokens >= 0);
