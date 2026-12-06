-- Authenticated Player only. DNF has no finished_at, so use race end time.
SELECT s.*, r.ended_at FROM v_race_scores s JOIN races r ON r.race_id=s.race_id
WHERE s.account_id=:account_id
ORDER BY r.ended_at DESC, s.result_id DESC LIMIT :page_size OFFSET :offset;
