-- Landsraad reveal watchdog. Port of DASH's landsraad-reveal-watchdog.sh
-- (snapetech/DuneAwakeningSelfHost, MIT): DASH saw a term start with its 25 tasks
-- but no day-one reveal, which leaves the board empty ("suspended") for players.
-- If the active term is over :min_age minutes old and still has tasks but no reveal
-- rows at all, this calls the game's own function to reveal day one (boards 0-4)
-- for both factions, as the game does at the start of a term. Anything else: no-op.
-- Prints "<term_id>|<rows>" after a repair, nothing otherwise.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '15s';
SELECT set_config('ptero_addons.min_age', :'min_age', true) AS min_age_set \gset
CREATE TEMP TABLE repaired (term_id bigint, revealed integer) ON COMMIT DROP;
DO $$
DECLARE
  v_term bigint; v_start timestamptz; v_day integer; v_tasks integer; v_reveals integer; v_houses text[]; v_rows integer;
BEGIN
  SELECT d.term_id, d.start_time, d.last_processed_reveal_day,
         (SELECT count(*) FROM dune.landsraad_tasks t WHERE t.term_id = d.term_id),
         (SELECT count(*) FROM dune.landsraad_task_reveal_state r JOIN dune.landsraad_tasks t ON t.id = r.task_id
           WHERE t.term_id = d.term_id),
         (SELECT array_agg(t.house_name ORDER BY t.board_index) FROM dune.landsraad_tasks t
           WHERE t.term_id = d.term_id AND t.board_index BETWEEN 0 AND 4)
    INTO v_term, v_start, v_day, v_tasks, v_reveals, v_houses
    FROM dune.landsraad_decree_term d
   WHERE now() >= d.start_time AND now() < d.end_time
   ORDER BY d.term_id DESC LIMIT 1;
  IF v_term IS NULL OR now() < v_start + make_interval(mins => current_setting('ptero_addons.min_age')::integer)
     OR v_tasks <> 25 OR v_day <> 0 OR v_reveals <> 0 OR coalesce(array_length(v_houses, 1), 0) <> 5 THEN
    RETURN;
  END IF;
  SELECT count(*) INTO v_rows
    FROM dune.landsraad_perform_daily_task_reveal(v_term, ARRAY['Atreides','Harkonnen']::text[], v_houses, 1);
  INSERT INTO repaired VALUES (v_term, v_rows);
END $$;
SELECT term_id || '|' || revealed FROM repaired;
COMMIT;
