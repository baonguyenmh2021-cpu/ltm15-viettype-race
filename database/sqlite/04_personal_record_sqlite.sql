-- Bind account from authenticated session, not client supplied identity.
WITH candidates AS (SELECT * FROM v_race_scores WHERE eligible=1 AND account_id=:account_id)
SELECT a.* FROM candidates a WHERE NOT EXISTS (
 SELECT 1 FROM candidates b WHERE (b.correct_chars * a.duration_ns > a.correct_chars * b.duration_ns
 OR (b.correct_chars * a.duration_ns = a.correct_chars * b.duration_ns AND (
   b.correct_chars * a.total_chars > a.correct_chars * b.total_chars
   OR (b.correct_chars * a.total_chars = a.correct_chars * b.total_chars AND (
     b.finished_at < a.finished_at
     OR (b.finished_at = a.finished_at AND b.result_id < a.result_id)
   ))
 )))
);
