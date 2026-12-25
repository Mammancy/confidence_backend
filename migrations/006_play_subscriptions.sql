-- PostgreSQL. Apply before deploying Play verification.
BEGIN;
ALTER TABLE users ADD COLUMN IF NOT EXISTS play_account_nonce VARCHAR(36);
CREATE UNIQUE INDEX IF NOT EXISTS ix_users_play_account_nonce ON users(play_account_nonce);
CREATE TABLE IF NOT EXISTS play_subscriptions (
    token_hash VARCHAR(64) PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    encrypted_token TEXT NOT NULL,
    product_id VARCHAR(150) NOT NULL,
    state VARCHAR(80) NOT NULL,
    expires_at TIMESTAMPTZ,
    acknowledged BOOLEAN NOT NULL DEFAULT FALSE,
    superseded BOOLEAN NOT NULL DEFAULT FALSE,
    verified_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_play_subscriptions_user_id ON play_subscriptions(user_id);
COMMIT;
