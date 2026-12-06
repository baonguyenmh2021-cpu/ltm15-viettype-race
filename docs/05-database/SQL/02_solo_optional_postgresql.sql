-- Optional P2: solo history. Apply after core schema.
BEGIN;
CREATE TABLE solo_results (
    practice_id uuid PRIMARY KEY NOT NULL,
    account_id bigint NOT NULL,
    text_version_id uuid NOT NULL,
    correct_chars integer NOT NULL,
    duration_ns bigint NOT NULL,
    started_at timestamptz NOT NULL,
    finished_at timestamptz NOT NULL,
    CHECK (correct_chars BETWEEN 0 AND 500),
    CHECK (duration_ns BETWEEN 1 AND 180000000000),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    FOREIGN KEY (text_version_id) REFERENCES typing_text_versions(text_version_id) ON DELETE RESTRICT ON UPDATE RESTRICT
);
CREATE INDEX idx_solo_account_time ON solo_results(account_id, finished_at);
COMMIT;
