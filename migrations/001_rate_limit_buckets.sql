-- PostgreSQL. Apply once through the controlled release process before deploying.
CREATE TABLE IF NOT EXISTS rate_limit_buckets (
    scope VARCHAR(64) NOT NULL,
    subject VARCHAR(64) NOT NULL,
    window_start BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    hits INTEGER NOT NULL,
    PRIMARY KEY (scope, subject, window_start)
);
CREATE INDEX IF NOT EXISTS ix_rate_limit_buckets_expiry ON rate_limit_buckets (expires_at);
