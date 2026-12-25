-- PostgreSQL. Review and apply before deploying community safety routes.
BEGIN;
CREATE TABLE IF NOT EXISTS community_blocks (
    id SERIAL PRIMARY KEY,
    blocker_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    blocked_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_community_block_pair UNIQUE (blocker_id, blocked_id)
);
CREATE INDEX IF NOT EXISTS ix_community_blocks_blocker_id ON community_blocks(blocker_id);
CREATE INDEX IF NOT EXISTS ix_community_blocks_blocked_id ON community_blocks(blocked_id);
CREATE TABLE IF NOT EXISTS community_reports (
    id SERIAL PRIMARY KEY,
    reporter_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    subject_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    reason VARCHAR(32) NOT NULL,
    details TEXT,
    status VARCHAR(16) NOT NULL DEFAULT 'open',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_community_reports_reporter_id ON community_reports(reporter_id);
CREATE INDEX IF NOT EXISTS ix_community_reports_subject_id ON community_reports(subject_id);
COMMIT;
