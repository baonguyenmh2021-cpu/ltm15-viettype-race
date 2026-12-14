"""Standard-library SQLite persistence for accounts, typing texts, races, and solo practice."""

import hashlib
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_DNS, uuid4, uuid5

from common.enums import Difficulty, ParticipantState
from common.text_utils import normalize_nfc
from server.business.race.models import TextPassage
from server.business.race.text_provider import default_passages
from server.persistence.jobs import PracticePersistenceJob, RacePersistenceJob
from server.repositories._shared import (
    RaceConstraintViolation,
    RaceStoreUnavailable,
    TextVersionConflictError,
    build_performance_summary,
    format_ghost_rows,
    format_practice_history_rows,
    iso_utc,
    iso_utc_fixed,
    read_verified_text_file,
    validate_text_length,
    vietnam_week_bounds,
    write_text_version_file,
)
from server.repositories.account_repository import (
    AccountConstraintViolation,
    AccountCredentials,
    AccountStoreUnavailable,
)


_SQLITE_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS accounts (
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
    ) STRICT
    """,
    """
    CREATE TABLE IF NOT EXISTS typing_texts (
        text_id TEXT PRIMARY KEY NOT NULL,
        status TEXT NOT NULL,
        created_by INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        CHECK (status IN ('ACTIVE','INACTIVE')),
        FOREIGN KEY (created_by) REFERENCES accounts(account_id) ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    "CREATE INDEX IF NOT EXISTS idx_texts_creator ON typing_texts(created_by)",
    """
    CREATE TABLE IF NOT EXISTS typing_text_versions (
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
        CHECK ((difficulty = 'EASY' AND char_count BETWEEN 50 AND 100)
            OR (difficulty = 'MEDIUM' AND char_count BETWEEN 101 AND 250)
            OR (difficulty = 'HARD' AND char_count BETWEEN 251 AND 500)),
        CHECK (length(trim(title)) BETWEEN 1 AND 100),
        CHECK (length(file_path) BETWEEN 1 AND 255),
        CHECK (length(content_hash) = 64),
        FOREIGN KEY (created_by) REFERENCES accounts(account_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
        FOREIGN KEY (text_id) REFERENCES typing_texts(text_id) ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    "CREATE INDEX IF NOT EXISTS idx_versions_creator ON typing_text_versions(created_by)",
    """
    CREATE TABLE IF NOT EXISTS races (
        race_id TEXT PRIMARY KEY NOT NULL,
        text_version_id TEXT NOT NULL,
        started_at TEXT NOT NULL,
        ended_at TEXT NOT NULL,
        participant_count INTEGER NOT NULL,
        end_reason TEXT NOT NULL,
        CHECK (participant_count BETWEEN 2 AND 8),
        CHECK (end_reason IN ('ALL_TERMINAL','TIMEOUT','SERVER_SHUTDOWN')),
        FOREIGN KEY (text_version_id) REFERENCES typing_text_versions(text_version_id) ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    "CREATE INDEX IF NOT EXISTS idx_races_text_version ON races(text_version_id)",
    """
    CREATE TABLE IF NOT EXISTS race_results (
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
        CHECK ((status = 'COMPLETED' AND rank IS NOT NULL AND rank BETWEEN 1 AND 8
                AND correct_chars IS NOT NULL AND correct_chars BETWEEN 0 AND 500
                AND duration_ns IS NOT NULL AND duration_ns BETWEEN 1 AND 180000000000
                AND finished_at IS NOT NULL AND dnf_reason IS NULL)
            OR (status = 'DNF' AND rank IS NULL AND correct_chars IS NULL
                AND duration_ns IS NULL AND finished_at IS NULL AND dnf_reason IS NOT NULL
                AND dnf_reason IN ('DISCONNECTED','LEFT_ROOM','TIMEOUT','SERVER_SHUTDOWN','ACCOUNT_LOCKED'))),
        FOREIGN KEY (race_id) REFERENCES races(race_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
        FOREIGN KEY (account_id) REFERENCES accounts(account_id) ON DELETE RESTRICT ON UPDATE RESTRICT
    ) STRICT
    """,
    "CREATE INDEX IF NOT EXISTS idx_results_account_time ON race_results(account_id, finished_at)",
    "CREATE INDEX IF NOT EXISTS idx_results_week ON race_results(finished_at, account_id)",
    """
    CREATE TABLE IF NOT EXISTS solo_results (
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
    ) STRICT
    """,
    "CREATE INDEX IF NOT EXISTS idx_solo_account_time ON solo_results(account_id, finished_at)",
    """
    CREATE VIEW IF NOT EXISTS v_race_scores AS
    SELECT rr.*, r.text_version_id, r.participant_count, tv.title, tv.difficulty,
           tv.char_count AS total_chars,
           CASE WHEN rr.status = 'COMPLETED'
                THEN 12000000000.0 * rr.correct_chars / rr.duration_ns END AS wpm,
           CASE WHEN rr.status = 'COMPLETED'
                THEN 100.0 * rr.correct_chars / tv.char_count END AS accuracy,
           CASE WHEN rr.status = 'COMPLETED' AND a.role = 'PLAYER'
                     AND rr.correct_chars * 5 >= tv.char_count * 4
                THEN 1 ELSE 0 END AS eligible
    FROM race_results rr
    JOIN races r ON r.race_id = rr.race_id
    JOIN typing_text_versions tv ON tv.text_version_id = r.text_version_id
    JOIN accounts a ON a.account_id = rr.account_id
    """,
)


def ensure_sqlite_schema(connection: sqlite3.Connection) -> None:
    """Create core LTM15 SQLite tables, indexes, and score view idempotently."""
    for statement in _SQLITE_SCHEMA_STATEMENTS:
        connection.execute(statement)


class _SqliteRepositoryBase:
    """Shared SQLite connection, WAL, foreign-key, and exception-mapping helper."""

    _constraint_error: type[RuntimeError] = RuntimeError
    _unavailable_error: type[RuntimeError] = RuntimeError

    def __init__(self, db_path: Path | str) -> None:
        raw = str(db_path)
        self._is_memory = raw == ":memory:"
        self._db_target = raw if self._is_memory else str(Path(db_path))
        self._lock = threading.RLock()

    @contextmanager
    def _connection(self, *, write: bool = False):
        conn: sqlite3.Connection | None = None
        try:
            with self._lock:
                if not self._is_memory:
                    Path(self._db_target).parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(self._db_target, timeout=5.0, isolation_level=None)
                conn.execute("PRAGMA foreign_keys = ON")
                conn.execute("PRAGMA busy_timeout = 5000")
                if not self._is_memory and write:
                    conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                try:
                    yield conn
                except Exception:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
                else:
                    if conn.in_transaction:
                        conn.commit()
        except sqlite3.IntegrityError:
            raise self._constraint_error("SQLite rejected write due to constraint.") from None
        except sqlite3.Error as error:
            raise self._unavailable_error(f"SQLite operation failed: {error}") from None
        finally:
            if conn is not None:
                conn.close()


class SqliteAccountRepository(_SqliteRepositoryBase):
    """Standard-library SQLite account persistence matching AccountRepository."""

    _constraint_error = AccountConstraintViolation
    _unavailable_error = AccountStoreUnavailable

    def __init__(self, db_path: Path | str = "data/db/viettype.db") -> None:
        super().__init__(db_path)

    def initialize(self) -> None:
        with self._connection(write=True) as connection:
            ensure_sqlite_schema(connection)
            connection.execute("""
                SELECT account_id, username, display_name, password_hash, password_salt,
                       password_iterations, role, status, created_at, updated_at
                FROM accounts LIMIT 0
            """)

    def username_exists(self, username: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM accounts WHERE username = ?", (username,),
            ).fetchone()
        return row is not None

    def find_credentials(self, username: str) -> AccountCredentials | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT account_id, display_name, password_hash, password_salt,
                       password_iterations, role, status
                FROM accounts WHERE username = ?
                """,
                (username,),
            ).fetchone()
        if row is None:
            return None
        return AccountCredentials(
            int(row[0]), row[1], bytes(row[2]), bytes(row[3]), int(row[4]), row[5], row[6],
        )

    def create_player(
        self,
        username: str,
        display_name: str,
        password_hash: bytes,
        password_salt: bytes,
        password_iterations: int,
    ) -> int | None:
        now = iso_utc_fixed(datetime.now(UTC))
        with self._connection(write=True) as connection:
            row = connection.execute(
                """
                INSERT INTO accounts (
                    username, display_name, password_hash, password_salt,
                    password_iterations, role, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'PLAYER', 'ACTIVE', ?, ?)
                ON CONFLICT(username) DO NOTHING
                RETURNING account_id
                """,
                (
                    username, display_name, password_hash, password_salt,
                    password_iterations, now, now,
                ),
            ).fetchone()
        return int(row[0]) if row is not None else None

    def find_profile(self, account_id: int) -> dict[str, object] | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT account_id, username, display_name, role FROM accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "player_id": int(row[0]),
            "username": row[1],
            "display_name": row[2],
            "role": row[3],
        }

    def find_credentials_by_id(self, account_id: int) -> AccountCredentials | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT account_id, display_name, password_hash, password_salt,
                       password_iterations, role, status
                FROM accounts WHERE account_id = ?
                """,
                (account_id,),
            ).fetchone()
        if row is None:
            return None
        return AccountCredentials(
            int(row[0]), row[1], bytes(row[2]), bytes(row[3]), int(row[4]), row[5], row[6],
        )

    def update_display_name(self, account_id: int, display_name: str) -> dict[str, object] | None:
        now = iso_utc_fixed(datetime.now(UTC))
        with self._connection(write=True) as connection:
            row = connection.execute(
                """
                UPDATE accounts
                SET display_name = ?, updated_at = ?
                WHERE account_id = ?
                RETURNING account_id, username, display_name, role
                """,
                (display_name, now, account_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "player_id": int(row[0]),
            "username": row[1],
            "display_name": row[2],
            "role": row[3],
        }

    def update_password(
        self, account_id: int, password_hash: bytes, password_salt: bytes, password_iterations: int,
    ) -> bool:
        now = iso_utc_fixed(datetime.now(UTC))
        with self._connection(write=True) as connection:
            row = connection.execute(
                """
                UPDATE accounts
                SET password_hash = ?, password_salt = ?, password_iterations = ?, updated_at = ?
                WHERE account_id = ?
                RETURNING account_id
                """,
                (password_hash, password_salt, password_iterations, now, account_id),
            ).fetchone()
        return row is not None

    def list_accounts(self, *, page: int, page_size: int) -> dict[str, object]:
        offset = (page - 1) * page_size
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT account_id, username, display_name, role, status, created_at,
                       COUNT(*) OVER () AS total
                FROM accounts
                ORDER BY account_id ASC
                LIMIT ? OFFSET ?
                """,
                (page_size, offset),
            ).fetchall()
            if rows:
                total = int(rows[0][6])
            else:
                total = int(connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
        entries = [
            {
                "player_id": int(row[0]),
                "username": row[1],
                "display_name": row[2],
                "role": row[3],
                "status": row[4],
                "created_at": iso_utc(row[5]),
            }
            for row in rows
        ]
        return {
            "page": page,
            "page_size": page_size,
            "total": total,
            "entries": entries,
        }

    def set_account_status(self, account_id: int, status: str) -> dict[str, object] | None:
        now = iso_utc_fixed(datetime.now(UTC))
        with self._connection(write=True) as connection:
            row = connection.execute(
                """
                UPDATE accounts
                SET status = ?, updated_at = ?
                WHERE account_id = ?
                RETURNING account_id, username, display_name, role, status, created_at
                """,
                (status, now, account_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "player_id": int(row[0]),
            "username": row[1],
            "display_name": row[2],
            "role": row[3],
            "status": row[4],
            "created_at": iso_utc(row[5]),
        }

    def account_stats(self) -> dict[str, int]:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*),
                       COALESCE(SUM(CASE WHEN role = 'PLAYER' AND status = 'ACTIVE' THEN 1 ELSE 0 END), 0),
                       COALESCE(SUM(CASE WHEN status = 'LOCKED' THEN 1 ELSE 0 END), 0)
                FROM accounts
                """
            ).fetchone()
        return {
            "total_accounts": int(row[0]),
            "active_players": int(row[1]),
            "locked_accounts": int(row[2]),
        }


class SqliteRaceRepository(_SqliteRepositoryBase):
    """Standard-library SQLite storage for texts, races, and results."""

    _constraint_error = RaceConstraintViolation
    _unavailable_error = RaceStoreUnavailable

    def __init__(
        self,
        db_path: Path | str = "data/db/viettype.db",
        *,
        texts_dir: Path | str = Path("data/texts"),
    ) -> None:
        super().__init__(db_path)
        self._texts_dir = Path(texts_dir)

    def initialize(self) -> None:
        with self._connection(write=True) as connection:
            ensure_sqlite_schema(connection)
            self._seed_default_texts(connection)

    def _seed_default_texts(self, connection: sqlite3.Connection) -> None:
        count = int(connection.execute("SELECT COUNT(*) FROM typing_text_versions").fetchone()[0])
        if count > 0:
            return
        admin_row = connection.execute(
            "SELECT account_id FROM accounts WHERE role = 'ADMIN' ORDER BY account_id LIMIT 1"
        ).fetchone()
        if admin_row is None:
            now = iso_utc_fixed(datetime.now(UTC))
            admin_row = connection.execute(
                """
                INSERT INTO accounts (
                    username, display_name, password_hash, password_salt,
                    password_iterations, role, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'ADMIN', 'LOCKED', ?, ?)
                ON CONFLICT(username) DO UPDATE SET username = excluded.username
                RETURNING account_id
                """,
                ("system_seed", "System Seed", os.urandom(32), os.urandom(16), 600_000, now, now),
            ).fetchone()
        admin_id = int(admin_row[0])
        self._texts_dir.mkdir(parents=True, exist_ok=True)
        now = iso_utc_fixed(datetime.now(UTC))
        for index, passage in enumerate(default_passages(), start=1):
            text_id = str(uuid5(NAMESPACE_DNS, f"ltm15.viettype.text.{index}"))
            rel_path = f"{passage.text_version_id}.txt"
            target_file = self._texts_dir / rel_path
            raw_bytes = passage.content.encode("utf-8")
            if not target_file.exists():
                tmp_file = self._texts_dir / f".{rel_path}.tmp"
                tmp_file.write_bytes(raw_bytes)
                tmp_file.replace(target_file)
            digest = hashlib.sha256(target_file.read_bytes()).hexdigest()
            connection.execute(
                """
                INSERT INTO typing_texts (text_id, status, created_by, created_at)
                VALUES (?, 'ACTIVE', ?, ?)
                ON CONFLICT(text_id) DO NOTHING
                """,
                (text_id, admin_id, now),
            )
            connection.execute(
                """
                INSERT INTO typing_text_versions (
                    text_version_id, text_id, version_no, title, difficulty,
                    char_count, file_path, content_hash, created_by, created_at
                ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(text_version_id) DO NOTHING
                """,
                (
                    passage.text_version_id,
                    text_id,
                    passage.title or f"Đoạn văn #{index}",
                    passage.difficulty.value,
                    passage.char_count,
                    rel_path,
                    digest,
                    admin_id,
                    now,
                ),
            )

    def load_active_passages(self) -> tuple[TextPassage, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                WITH latest AS (
                    SELECT tv.text_version_id, tv.difficulty, tv.title,
                           tv.char_count, tv.file_path, tv.content_hash,
                           ROW_NUMBER() OVER (PARTITION BY tv.text_id ORDER BY tv.version_no DESC) AS rn
                    FROM typing_text_versions tv
                    JOIN typing_texts tt ON tt.text_id = tv.text_id
                    WHERE tt.status = 'ACTIVE'
                )
                SELECT text_version_id, difficulty, title, char_count, file_path, content_hash
                FROM latest
                WHERE rn = 1
                ORDER BY text_version_id ASC
                """
            ).fetchall()

        passages: list[TextPassage] = []
        for version_id, difficulty, title, char_count, rel_path, expected_hash in rows:
            file_path = (self._texts_dir / rel_path).resolve()
            if not file_path.is_file():
                continue
            raw_bytes = file_path.read_bytes()
            if hashlib.sha256(raw_bytes).hexdigest() != expected_hash:
                continue
            passages.append(
                TextPassage(
                    text_version_id=version_id,
                    difficulty=Difficulty(difficulty),
                    content=raw_bytes.decode("utf-8"),
                    char_count=int(char_count),
                    title=title,
                )
            )
        return tuple(passages)

    def save_race_results(self, job: RacePersistenceJob) -> None:
        if not job.player_results:
            return
        started_iso = iso_utc_fixed(job.started_at)
        ended_iso = iso_utc_fixed(job.ended_at)
        with self._connection(write=True) as connection:
            connection.execute(
                """
                INSERT INTO races (
                    race_id, text_version_id, started_at, ended_at,
                    participant_count, end_reason
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(race_id) DO NOTHING
                """,
                (
                    job.race_id,
                    job.text_version_id,
                    started_iso,
                    ended_iso,
                    job.participant_count,
                    job.end_reason,
                ),
            )
            for item in job.player_results:
                is_completed = item.status is ParticipantState.COMPLETED
                finished_iso = iso_utc_fixed(item.finished_at) if (is_completed and item.finished_at) else None
                connection.execute(
                    """
                    INSERT INTO race_results (
                        race_id, account_id, status, rank,
                        correct_chars, duration_ns, finished_at, dnf_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(race_id, account_id) DO NOTHING
                    """,
                    (
                        job.race_id,
                        item.account_id,
                        item.status.value,
                        item.rank if is_completed else None,
                        item.correct_chars if is_completed else None,
                        item.duration_ns if is_completed else None,
                        finished_iso,
                        None if is_completed else item.dnf_reason,
                    ),
                )

    def get_weekly_leaderboard(
        self, *, week_start: str, page: int, page_size: int,
    ) -> dict[str, object]:
        start_utc, end_utc, week_end_exclusive = vietnam_week_bounds(week_start)
        start_iso = iso_utc_fixed(start_utc)
        end_iso = iso_utc_fixed(end_utc)
        offset = (page - 1) * page_size
        with self._connection() as connection:
            rows = connection.execute(
                """
                WITH candidates AS (
                    SELECT s.* FROM v_race_scores s
                    WHERE s.eligible = 1
                      AND s.finished_at >= ?
                      AND s.finished_at < ?
                ), best AS (
                    SELECT a.* FROM candidates a
                    WHERE NOT EXISTS (
                        SELECT 1 FROM candidates b
                        WHERE b.account_id = a.account_id AND (
                            b.correct_chars * a.duration_ns > a.correct_chars * b.duration_ns
                            OR (b.correct_chars * a.duration_ns = a.correct_chars * b.duration_ns AND (
                                b.correct_chars * a.total_chars > a.correct_chars * b.total_chars
                                OR (b.correct_chars * a.total_chars = a.correct_chars * b.total_chars AND (
                                    b.finished_at < a.finished_at
                                    OR (b.finished_at = a.finished_at AND b.result_id < a.result_id)
                                ))
                            ))
                        )
                    )
                ), ranked AS (
                    SELECT a.*, 1 + (
                        SELECT COUNT(*) FROM best b WHERE (
                            b.correct_chars * a.duration_ns > a.correct_chars * b.duration_ns
                            OR (b.correct_chars * a.duration_ns = a.correct_chars * b.duration_ns AND (
                                b.correct_chars * a.total_chars > a.correct_chars * b.total_chars
                                OR (b.correct_chars * a.total_chars = a.correct_chars * b.total_chars AND (
                                    b.finished_at < a.finished_at
                                    OR (b.finished_at = a.finished_at AND b.result_id < a.result_id)
                                ))
                            ))
                        )
                    ) AS leaderboard_rank
                    FROM best a
                )
                SELECT r.leaderboard_rank, r.account_id, u.display_name, r.race_id,
                       r.wpm, r.accuracy, COUNT(*) OVER () AS total
                FROM ranked r
                JOIN accounts u ON u.account_id = r.account_id
                ORDER BY leaderboard_rank
                LIMIT ? OFFSET ?
                """,
                (start_iso, end_iso, page_size, offset),
            ).fetchall()
            if rows:
                total = int(rows[0][6])
            else:
                total = int(
                    connection.execute(
                        """
                        SELECT COUNT(DISTINCT account_id) FROM v_race_scores
                        WHERE eligible = 1 AND finished_at >= ? AND finished_at < ?
                        """,
                        (start_iso, end_iso),
                    ).fetchone()[0]
                )
        entries = [
            {
                "rank": int(row[0]),
                "player_id": int(row[1]),
                "display_name": row[2],
                "race_id": row[3],
                "wpm": round(float(row[4]), 2),
                "accuracy": round(float(row[5]), 2),
            }
            for row in rows
        ]
        return {
            "week_start": week_start,
            "week_end_exclusive": week_end_exclusive,
            "page": page,
            "page_size": page_size,
            "total": total,
            "entries": entries,
        }

    def get_personal_records(
        self, *, account_id: int, difficulty: Difficulty | None = None,
    ) -> dict[str, object]:
        best_sql = """
            WITH candidates AS (
                SELECT * FROM v_race_scores
                WHERE eligible = 1 AND account_id = ? {diff_clause}
            )
            SELECT a.race_id, a.difficulty, a.title, a.wpm, a.accuracy,
                   a.duration_ns, a.finished_at
            FROM candidates a
            WHERE NOT EXISTS (
                SELECT 1 FROM candidates b WHERE (
                    b.correct_chars * a.duration_ns > a.correct_chars * b.duration_ns
                    OR (b.correct_chars * a.duration_ns = a.correct_chars * b.duration_ns AND (
                        b.correct_chars * a.total_chars > a.correct_chars * b.total_chars
                        OR (b.correct_chars * a.total_chars = a.correct_chars * b.total_chars AND (
                            b.finished_at < a.finished_at
                            OR (b.finished_at = a.finished_at AND b.result_id < a.result_id)
                        ))
                    ))
                )
            )
            LIMIT 1
        """

        def _row_to_record(row) -> dict[str, object] | None:
            if row is None:
                return None
            return {
                "race_id": row[0],
                "difficulty": row[1],
                "title": row[2],
                "wpm": round(float(row[3]), 2),
                "accuracy": round(float(row[4]), 2),
                "duration_ms": max(1, round(int(row[5]) / 1_000_000)),
                "finished_at": iso_utc(row[6]),
            }

        with self._connection() as connection:
            if difficulty is not None:
                overall_row = connection.execute(
                    best_sql.format(diff_clause="AND difficulty = ?"),
                    (account_id, difficulty.value),
                ).fetchone()
            else:
                overall_row = connection.execute(
                    best_sql.format(diff_clause=""), (account_id,),
                ).fetchone()
            by_difficulty: dict[str, dict[str, object] | None] = {}
            levels = (difficulty,) if difficulty is not None else tuple(Difficulty)
            for level in levels:
                row = connection.execute(
                    best_sql.format(diff_clause="AND difficulty = ?"),
                    (account_id, level.value),
                ).fetchone()
                by_difficulty[level.value] = _row_to_record(row)

        return {
            "best_wpm": _row_to_record(overall_row),
            "records_by_difficulty": by_difficulty,
        }

    def get_history(
        self, *, account_id: int, page: int, page_size: int, status: str | None = None,
    ) -> dict[str, object]:
        offset = (page - 1) * page_size
        where = "s.account_id = ?"
        params: list[object] = [account_id]
        if status is not None:
            where += " AND s.status = ?"
            params.append(status)

        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT s.race_id, s.title, s.difficulty, s.status, s.rank,
                       s.wpm, s.accuracy, s.duration_ns, r.ended_at, s.dnf_reason,
                       COUNT(*) OVER () AS total
                FROM v_race_scores s
                JOIN races r ON r.race_id = s.race_id
                WHERE {where}
                ORDER BY r.ended_at DESC, s.result_id DESC
                LIMIT ? OFFSET ?
                """,
                (*params, page_size, offset),
            ).fetchall()
            if rows:
                total = int(rows[0][10])
            else:
                total = int(
                    connection.execute(
                        f"SELECT COUNT(*) FROM v_race_scores s WHERE {where}",
                        tuple(params),
                    ).fetchone()[0]
                )
        entries = [
            {
                "race_id": row[0],
                "title": row[1],
                "difficulty": row[2],
                "status": row[3],
                "rank": int(row[4]) if row[4] is not None else None,
                "wpm": round(float(row[5]), 2) if row[5] is not None else None,
                "accuracy": round(float(row[6]), 2) if row[6] is not None else None,
                "duration_ms": max(1, round(int(row[7]) / 1_000_000)) if row[7] is not None else None,
                "ended_at": iso_utc(row[8]),
                "dnf_reason": row[9],
            }
            for row in rows
        ]
        return {
            "page": page,
            "page_size": page_size,
            "total": total,
            "entries": entries,
        }

    def get_race_detail(self, *, account_id: int, race_id: str) -> dict[str, object] | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT s.race_id, s.text_version_id, s.title, s.difficulty,
                       s.total_chars, s.participant_count, r.started_at, r.ended_at,
                       r.end_reason, s.status, s.rank, s.correct_chars, s.wpm, s.accuracy,
                       s.duration_ns, s.finished_at, s.dnf_reason
                FROM v_race_scores s
                JOIN races r ON r.race_id = s.race_id
                WHERE s.race_id = ? AND s.account_id = ?
                """,
                (race_id, account_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "race_id": row[0],
            "text_version_id": row[1],
            "title": row[2],
            "difficulty": row[3],
            "total_chars": int(row[4]),
            "participant_count": int(row[5]),
            "started_at": iso_utc(row[6]),
            "ended_at": iso_utc(row[7]),
            "end_reason": row[8],
            "status": row[9],
            "rank": int(row[10]) if row[10] is not None else None,
            "correct_chars": int(row[11]) if row[11] is not None else None,
            "wpm": round(float(row[12]), 2) if row[12] is not None else None,
            "accuracy": round(float(row[13]), 2) if row[13] is not None else None,
            "duration_ms": max(1, round(int(row[14]) / 1_000_000)) if row[14] is not None else None,
            "finished_at": iso_utc(row[15]),
            "dnf_reason": row[16],
        }

    def save_solo_result(self, job: PracticePersistenceJob) -> None:
        started_iso = iso_utc_fixed(job.started_at)
        finished_iso = iso_utc_fixed(job.finished_at)
        with self._connection(write=True) as connection:
            connection.execute(
                """
                INSERT INTO solo_results (
                    practice_id, account_id, text_version_id, correct_chars,
                    duration_ns, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(practice_id) DO NOTHING
                """,
                (
                    job.practice_id,
                    job.account_id,
                    job.text_version_id,
                    job.correct_chars,
                    job.duration_ns,
                    started_iso,
                    finished_iso,
                ),
            )

    def get_best_solo_ghosts(
        self, *, account_id: int, difficulty: Difficulty,
    ) -> dict[str, dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                WITH ranked AS (
                    SELECT sr.text_version_id,
                           tv.char_count,
                           sr.correct_chars,
                           sr.duration_ns,
                           ROW_NUMBER() OVER (
                               PARTITION BY sr.text_version_id
                               ORDER BY (CAST(sr.correct_chars AS REAL) / sr.duration_ns) DESC,
                                        sr.duration_ns ASC,
                                        sr.finished_at DESC
                           ) AS rn
                    FROM solo_results sr
                    JOIN typing_text_versions tv ON tv.text_version_id = sr.text_version_id
                    JOIN typing_texts tt ON tt.text_id = tv.text_id
                    WHERE sr.account_id = ?
                      AND tv.difficulty = ?
                      AND tt.status = 'ACTIVE'
                      AND sr.correct_chars * 2 >= tv.char_count
                )
                SELECT text_version_id, char_count, correct_chars, duration_ns
                FROM ranked
                WHERE rn = 1
                """,
                (account_id, difficulty.value),
            ).fetchall()
        return format_ghost_rows(rows)

    def get_practice_history(
        self, *, account_id: int, page: int, page_size: int,
    ) -> dict[str, object]:
        offset = (page - 1) * page_size
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT sr.practice_id, tv.title, tv.difficulty, tv.char_count,
                       sr.correct_chars, sr.duration_ns, sr.started_at, sr.finished_at,
                       COUNT(*) OVER () AS total
                FROM solo_results sr
                JOIN typing_text_versions tv ON tv.text_version_id = sr.text_version_id
                WHERE sr.account_id = ?
                ORDER BY sr.finished_at DESC, sr.practice_id DESC
                LIMIT ? OFFSET ?
                """,
                (account_id, page_size, offset),
            ).fetchall()
            if rows:
                total = int(rows[0][8])
            else:
                total = int(
                    connection.execute(
                        "SELECT COUNT(*) FROM solo_results WHERE account_id = ?",
                        (account_id,),
                    ).fetchone()[0]
                )
        entries = format_practice_history_rows(rows)
        return {
            "page": page,
            "page_size": page_size,
            "total": total,
            "entries": entries,
        }

    def get_performance(
        self, *, account_id: int, from_date: str, to_date: str,
    ) -> dict[str, object]:
        from server.repositories._shared import vietnam_date_range_bounds

        start_utc, end_utc = vietnam_date_range_bounds(from_date, to_date)
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT r.ended_at, s.status, s.wpm, s.accuracy
                FROM v_race_scores s
                JOIN races r ON r.race_id = s.race_id
                WHERE s.account_id = ?
                  AND r.ended_at >= ?
                  AND r.ended_at < ?
                ORDER BY r.ended_at ASC
                """,
                (account_id, iso_utc_fixed(start_utc), iso_utc_fixed(end_utc)),
            ).fetchall()
        return build_performance_summary(rows, from_date=from_date, to_date=to_date)

    def list_texts(
        self,
        *,
        page: int,
        page_size: int,
        difficulty: Difficulty | None = None,
        status: str | None = None,
    ) -> dict[str, object]:
        clauses = ["rn = 1"]
        params: list[object] = []
        if difficulty is not None:
            clauses.append("difficulty = ?")
            params.append(difficulty.value)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = " AND ".join(clauses)
        offset = (page - 1) * page_size
        base_cte = """
            WITH latest AS (
                SELECT tt.text_id AS text_id,
                       tv.version_no,
                       tv.text_version_id AS text_version_id,
                       tv.title,
                       tv.difficulty,
                       tv.char_count,
                       tt.status,
                       tv.created_at,
                       ROW_NUMBER() OVER (PARTITION BY tt.text_id ORDER BY tv.version_no DESC) AS rn
                FROM typing_texts tt
                JOIN typing_text_versions tv ON tv.text_id = tt.text_id
            )
        """
        with self._connection() as connection:
            rows = connection.execute(
                f"""{base_cte}
                SELECT text_id, version_no, text_version_id, title, difficulty,
                       char_count, status, created_at, COUNT(*) OVER () AS total
                FROM latest
                WHERE {where}
                ORDER BY created_at DESC, text_id ASC
                LIMIT ? OFFSET ?
                """,
                (*params, page_size, offset),
            ).fetchall()
            if rows:
                total = int(rows[0][8])
            else:
                total = int(
                    connection.execute(
                        f"{base_cte} SELECT COUNT(*) FROM latest WHERE {where}",
                        tuple(params),
                    ).fetchone()[0]
                )
        entries = [
            {
                "text_id": row[0],
                "version": int(row[1]),
                "text_version_id": row[2],
                "title": row[3],
                "difficulty": row[4],
                "char_count": int(row[5]),
                "status": row[6],
                "created_at": iso_utc(row[7]),
            }
            for row in rows
        ]
        return {
            "page": page,
            "page_size": page_size,
            "total": total,
            "entries": entries,
        }

    def get_text(self, *, text_id: str, version: int) -> dict[str, object] | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT tt.text_id, tv.version_no, tv.text_version_id,
                       tv.title, tv.difficulty, tv.char_count, tt.status,
                       tv.file_path, tv.content_hash, tv.created_at
                FROM typing_texts tt
                JOIN typing_text_versions tv ON tv.text_id = tt.text_id
                WHERE tt.text_id = ? AND tv.version_no = ?
                """,
                (text_id, version),
            ).fetchone()
        if row is None:
            return None
        content = read_verified_text_file(self._texts_dir, row[7], row[8])
        return {
            "text_id": row[0],
            "version": int(row[1]),
            "text_version_id": row[2],
            "title": row[3],
            "difficulty": row[4],
            "char_count": int(row[5]),
            "status": row[6],
            "content": content,
            "created_at": iso_utc(row[9]),
        }

    def add_text(
        self, *, title: str, content: str, difficulty: Difficulty, created_by: int,
    ) -> dict[str, object]:
        normalized, char_count = validate_text_length(content, difficulty)
        clean_title = normalize_nfc(title).strip()
        text_id = str(uuid4())
        text_version_id = str(uuid4())
        rel_path, digest = write_text_version_file(self._texts_dir, text_version_id, normalized)
        now_dt = datetime.now(UTC)
        now = iso_utc_fixed(now_dt)
        with self._connection(write=True) as connection:
            connection.execute(
                "INSERT INTO typing_texts (text_id, status, created_by, created_at) VALUES (?, 'ACTIVE', ?, ?)",
                (text_id, created_by, now),
            )
            connection.execute(
                """
                INSERT INTO typing_text_versions (
                    text_version_id, text_id, version_no, title, difficulty,
                    char_count, file_path, content_hash, created_by, created_at
                ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    text_version_id, text_id, clean_title, difficulty.value,
                    char_count, rel_path, digest, created_by, now,
                ),
            )
        return {
            "text_id": text_id,
            "version": 1,
            "text_version_id": text_version_id,
            "title": clean_title,
            "difficulty": difficulty.value,
            "char_count": char_count,
            "status": "ACTIVE",
            "created_at": iso_utc(now_dt),
        }

    def update_text(
        self,
        *,
        text_id: str,
        expected_version: int,
        title: str,
        content: str,
        difficulty: Difficulty,
        created_by: int,
    ) -> dict[str, object] | None:
        normalized, char_count = validate_text_length(content, difficulty)
        clean_title = normalize_nfc(title).strip()
        new_version_id = str(uuid4())
        now_dt = datetime.now(UTC)
        now = iso_utc_fixed(now_dt)
        with self._connection(write=True) as connection:
            text_row = connection.execute(
                "SELECT status FROM typing_texts WHERE text_id = ?",
                (text_id,),
            ).fetchone()
            if text_row is None:
                return None
            current_version = int(
                connection.execute(
                    "SELECT COALESCE(MAX(version_no), 0) FROM typing_text_versions WHERE text_id = ?",
                    (text_id,),
                ).fetchone()[0]
            )
            if current_version != expected_version:
                raise TextVersionConflictError("Text version conflict.")
            next_version = expected_version + 1
            rel_path, digest = write_text_version_file(self._texts_dir, new_version_id, normalized)
            connection.execute(
                """
                INSERT INTO typing_text_versions (
                    text_version_id, text_id, version_no, title, difficulty,
                    char_count, file_path, content_hash, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_version_id, text_id, next_version, clean_title, difficulty.value,
                    char_count, rel_path, digest, created_by, now,
                ),
            )
        return {
            "text_id": text_id,
            "version": next_version,
            "text_version_id": new_version_id,
            "title": clean_title,
            "difficulty": difficulty.value,
            "char_count": char_count,
            "status": text_row[0],
            "created_at": iso_utc(now_dt),
        }

    def set_text_status(self, *, text_id: str, status: str) -> dict[str, object] | None:
        with self._connection(write=True) as connection:
            updated = connection.execute(
                "UPDATE typing_texts SET status = ? WHERE text_id = ? RETURNING text_id, status",
                (status, text_id),
            ).fetchone()
            if updated is None:
                return None
            ver = connection.execute(
                """
                SELECT version_no, text_version_id, title, difficulty, char_count, created_at
                FROM typing_text_versions
                WHERE text_id = ?
                ORDER BY version_no DESC LIMIT 1
                """,
                (text_id,),
            ).fetchone()
        return {
            "text_id": updated[0],
            "version": int(ver[0]),
            "text_version_id": ver[1],
            "title": ver[2],
            "difficulty": ver[3],
            "char_count": int(ver[4]),
            "status": updated[1],
            "created_at": iso_utc(ver[5]),
        }

    def business_stats(self) -> dict[str, int]:
        with self._connection() as connection:
            texts_row = connection.execute(
                """
                SELECT COUNT(*),
                       COALESCE(SUM(CASE WHEN status = 'ACTIVE' THEN 1 ELSE 0 END), 0)
                FROM typing_texts
                """
            ).fetchone()
            races_count = int(connection.execute("SELECT COUNT(*) FROM races").fetchone()[0])
            solo_count = int(connection.execute("SELECT COUNT(*) FROM solo_results").fetchone()[0])
        return {
            "total_texts": int(texts_row[0]),
            "active_texts": int(texts_row[1]),
            "total_races": races_count,
            "total_solo_practices": solo_count,
        }
