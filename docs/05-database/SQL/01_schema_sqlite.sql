-- LTM15 draft v1.0; new empty database only. No DROP.
-- Five core tables; optional solo_results in separate migration.
PRAGMA foreign_keys = ON;
BEGIN;
CREATE TABLE accounts (
    account_id INTEGER PRIMARY KEY NOT NULL,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash BLOB NOT NULL,
    password_salt BLOB NOT NULL,
    password_iterations INTEGER NOT NULL,
    role TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (role IN ('PLAYER','ADMIN')),
    CHECK (status IN ('ACTIVE','LOCKED')),
    CHECK (password_iterations > 0),
    CHECK (length(username) BETWEEN 1 AND 24),
    CHECK (username = lower(username)),
    CHECK (length(trim(display_name)) BETWEEN 1 AND 50),
    CHECK (length(password_hash) = 32),
    CHECK (length(password_salt) >= 16)
) STRICT;
CREATE TABLE typing_texts (
    text_id TEXT PRIMARY KEY NOT NULL,
    status TEXT NOT NULL,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (status IN ('ACTIVE','INACTIVE')),
    FOREIGN KEY (created_by) REFERENCES accounts(account_id) ON DELETE RESTRICT ON UPDATE RESTRICT
) STRICT;
CREATE INDEX idx_texts_creator ON typing_texts(created_by);
CREATE TABLE typing_text_versions (
    text_version_id TEXT PRIMARY KEY NOT NULL,
    text_id TEXT NOT NULL,
    version_no INTEGER NOT NULL,
    title TEXT NOT NULL,
    difficulty TEXT NOT NULL,
    char_count INTEGER NOT NULL,
    file_path TEXT NOT NULL UNIQUE,
    content_hash TEXT NOT NULL,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (text_id, version_no),
    CHECK (version_no > 0),
    CHECK ((difficulty = 'EASY' AND char_count BETWEEN 50 AND 100) OR (difficulty = 'MEDIUM' AND char_count BETWEEN 101 AND 250) OR (difficulty = 'HARD' AND char_count BETWEEN 251 AND 500)),
    CHECK (length(trim(title)) BETWEEN 1 AND 100),
    CHECK (length(file_path) BETWEEN 1 AND 255),
    CHECK (length(content_hash) = 64),
    FOREIGN KEY (created_by) REFERENCES accounts(account_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (text_id) REFERENCES typing_texts(text_id) ON DELETE RESTRICT ON UPDATE RESTRICT
) STRICT;
CREATE INDEX idx_versions_creator ON typing_text_versions(created_by);
CREATE TABLE races (
    race_id TEXT PRIMARY KEY NOT NULL,
    text_version_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    participant_count INTEGER NOT NULL,
    end_reason TEXT NOT NULL,
    CHECK (participant_count BETWEEN 2 AND 8),
    CHECK (end_reason IN ('ALL_TERMINAL','TIMEOUT','SERVER_SHUTDOWN')),
    FOREIGN KEY (text_version_id) REFERENCES typing_text_versions(text_version_id) ON DELETE RESTRICT ON UPDATE RESTRICT
) STRICT;
CREATE INDEX idx_races_text_version ON races(text_version_id);
CREATE TABLE race_results (
    result_id INTEGER PRIMARY KEY NOT NULL,
    race_id TEXT NOT NULL,
    account_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    rank INTEGER,
    correct_chars INTEGER,
    duration_ns INTEGER,
    finished_at TEXT,
    dnf_reason TEXT,
    UNIQUE (race_id, account_id),
    UNIQUE (race_id, rank),
    CHECK ((status = 'COMPLETED' AND rank IS NOT NULL AND rank BETWEEN 1 AND 8 AND correct_chars IS NOT NULL AND correct_chars BETWEEN 0 AND 500 AND duration_ns IS NOT NULL AND duration_ns BETWEEN 1 AND 180000000000 AND finished_at IS NOT NULL AND dnf_reason IS NULL) OR (status = 'DNF' AND rank IS NULL AND correct_chars IS NULL AND duration_ns IS NULL AND finished_at IS NULL AND dnf_reason IS NOT NULL AND dnf_reason IN ('DISCONNECTED','LEFT_ROOM','TIMEOUT','SERVER_SHUTDOWN','ACCOUNT_LOCKED'))),
    FOREIGN KEY (race_id) REFERENCES races(race_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE RESTRICT ON UPDATE RESTRICT
) STRICT;
CREATE INDEX idx_results_account_time ON race_results(account_id, finished_at);
CREATE INDEX idx_results_week ON race_results(finished_at, account_id);
CREATE VIEW v_race_scores AS
SELECT rr.*, r.text_version_id, r.participant_count, tv.title, tv.difficulty,
       tv.char_count AS total_chars,
       CASE WHEN rr.status = 'COMPLETED' THEN 12000000000.0 * rr.correct_chars / rr.duration_ns END AS wpm,
       CASE WHEN rr.status = 'COMPLETED' THEN 100.0 * rr.correct_chars / tv.char_count END AS accuracy,
       CASE WHEN rr.status = 'COMPLETED' AND a.role = 'PLAYER' AND rr.correct_chars * 5 >= tv.char_count * 4 THEN 1 ELSE 0 END AS eligible
FROM race_results rr JOIN races r ON r.race_id = rr.race_id
JOIN typing_text_versions tv ON tv.text_version_id = r.text_version_id
JOIN accounts a ON a.account_id = rr.account_id;
COMMIT;
