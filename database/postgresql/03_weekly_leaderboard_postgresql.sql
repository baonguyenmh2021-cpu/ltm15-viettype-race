-- Weekly leaderboard; interval [start_utc,end_utc), example 30 Nov–7 Dec Vietnam.
-- PostgreSQL: replace sample constants in pgAdmin; application must bind parameters.
-- SQLite: bind named parameters via sqlite3; timestamps fixed UTC format.
WITH candidates AS (
 SELECT s.* FROM v_race_scores s
 WHERE eligible = 1 AND finished_at >= CAST('2026-11-29T17:00:00.000000Z' AS timestamptz) AND finished_at < CAST('2026-12-06T17:00:00.000000Z' AS timestamptz)
), best AS (
 SELECT a.* FROM candidates a WHERE NOT EXISTS (
  SELECT 1 FROM candidates b WHERE b.account_id = a.account_id AND (b.correct_chars * a.duration_ns > a.correct_chars * b.duration_ns
 OR (b.correct_chars * a.duration_ns = a.correct_chars * b.duration_ns AND (
   b.correct_chars * a.total_chars > a.correct_chars * b.total_chars
   OR (b.correct_chars * a.total_chars = a.correct_chars * b.total_chars AND (
     b.finished_at < a.finished_at
     OR (b.finished_at = a.finished_at AND b.result_id < a.result_id)
   ))
 )))
 )
), ranked AS (
 SELECT a.*, 1 + (SELECT COUNT(*) FROM best b WHERE (b.correct_chars * a.duration_ns > a.correct_chars * b.duration_ns
 OR (b.correct_chars * a.duration_ns = a.correct_chars * b.duration_ns AND (
   b.correct_chars * a.total_chars > a.correct_chars * b.total_chars
   OR (b.correct_chars * a.total_chars = a.correct_chars * b.total_chars AND (
     b.finished_at < a.finished_at
     OR (b.finished_at = a.finished_at AND b.result_id < a.result_id)
   ))
 )))) AS leaderboard_rank
 FROM best a
)
SELECT r.leaderboard_rank, r.account_id, u.display_name, r.race_id, r.wpm, r.accuracy,
       COUNT(*) OVER () AS total
FROM ranked r JOIN accounts u ON u.account_id = r.account_id
ORDER BY leaderboard_rank LIMIT 20 OFFSET 0;
