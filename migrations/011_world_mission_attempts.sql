-- PostgreSQL. Apply before enabling repeatable missions.
BEGIN;
CREATE TABLE IF NOT EXISTS world_mission_attempts (
    id SERIAL PRIMARY KEY,
    mission_id INTEGER NOT NULL REFERENCES world_missions(id) ON DELETE CASCADE,
    reflection TEXT,
    completed_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_world_mission_attempts_mission_id ON world_mission_attempts(mission_id);
COMMIT;
