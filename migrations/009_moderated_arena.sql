-- PostgreSQL. Review and apply before deploying the moderated Arena API.
BEGIN;
CREATE TABLE IF NOT EXISTS arena_entries (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    prompt_key VARCHAR(64) NOT NULL,
    side VARCHAR(16) NOT NULL,
    text TEXT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_arena_entry_user_prompt UNIQUE (user_id, prompt_key)
);
CREATE INDEX IF NOT EXISTS ix_arena_entries_user_id ON arena_entries(user_id);
CREATE INDEX IF NOT EXISTS ix_arena_entries_prompt_key ON arena_entries(prompt_key);
CREATE INDEX IF NOT EXISTS ix_arena_entries_status ON arena_entries(status);
CREATE TABLE IF NOT EXISTS arena_votes (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    entry_id INTEGER NOT NULL REFERENCES arena_entries(id) ON DELETE CASCADE,
    prompt_key VARCHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_arena_vote_user_prompt UNIQUE (user_id, prompt_key)
);
CREATE INDEX IF NOT EXISTS ix_arena_votes_user_id ON arena_votes(user_id);
CREATE INDEX IF NOT EXISTS ix_arena_votes_entry_id ON arena_votes(entry_id);
COMMIT;
