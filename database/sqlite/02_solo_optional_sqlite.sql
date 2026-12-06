-- Optional P2: solo history. Apply after core schema.
PRAGMA foreign_keys = ON;
BEGIN;
CREATE TABLE solo_results (
    practice_id TEXT PRIMARY KEY NOT NULL,
    account_id INTEGER NOT NULL,
    text_version_id TEXT NOT NULL,
    correct_chars INTEGER NOT NULL,
    duration_ns INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    CHECK (correct_chars BETWEEN 0 AND 500),
    CHECK (duration_ns BETWEEN 1 AND 180000000000),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (text_version_id) REFERENCES typing_text_versions(text_version_id) ON DELETE RESTRICT ON UPDATE RESTRICT
) STRICT;
CREATE INDEX idx_solo_account_time ON solo_results(account_id, finished_at);
COMMIT;
