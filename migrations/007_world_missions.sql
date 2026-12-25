-- PostgreSQL. Apply before deploying the Real World Missions API.
BEGIN;
CREATE TABLE IF NOT EXISTS world_missions (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    mission_key VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'assigned',
    reflection TEXT,
    assigned_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMPTZ,
    CONSTRAINT uq_world_mission_user_key UNIQUE (user_id, mission_key)
);
CREATE INDEX IF NOT EXISTS ix_world_missions_user_id ON world_missions(user_id);
COMMIT;
