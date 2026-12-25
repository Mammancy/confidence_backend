-- PostgreSQL. Apply before deploying server-managed access grants.
CREATE TABLE IF NOT EXISTS access_grants (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    plan_id VARCHAR(32) NOT NULL CHECK (plan_id IN ('premium')),
    expires_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
