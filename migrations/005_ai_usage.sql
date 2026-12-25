-- PostgreSQL. Apply through the controlled release process before deploying.
BEGIN;
CREATE TABLE IF NOT EXISTS ai_usage_buckets (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    usage_date DATE NOT NULL,
    requests_used INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    in_flight INTEGER NOT NULL DEFAULT 0,
    CONSTRAINT uq_ai_usage_user_date UNIQUE (user_id, usage_date)
);
CREATE INDEX IF NOT EXISTS ix_ai_usage_buckets_user_id ON ai_usage_buckets(user_id);
CREATE TABLE IF NOT EXISTS ai_usage_records (
    id VARCHAR(36) PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    bucket_id INTEGER NOT NULL REFERENCES ai_usage_buckets(id),
    plan_id VARCHAR(32) NOT NULL,
    provider VARCHAR(100) NOT NULL,
    model VARCHAR(160) NOT NULL,
    reserved_attempts INTEGER NOT NULL,
    tokens_per_attempt INTEGER NOT NULL,
    attempts INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    charged_tokens INTEGER NOT NULL,
    status VARCHAR(24) NOT NULL,
    lease_until TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_ai_usage_records_user_id ON ai_usage_records(user_id);
CREATE INDEX IF NOT EXISTS ix_ai_usage_records_bucket_id ON ai_usage_records(bucket_id);
COMMIT;
