-- Landsraad task goals for a small group. Idea from DASH's tune-landsraad-goals.sh
-- (snapetech/DuneAwakeningSelfHost, MIT); written for this project, and unlike DASH
-- it never replaces the game's own procedures: it adjusts the running term's tasks.
--
-- Run once a minute by core/scripts/addons.sh with -v target=<points> (0 = the game's
-- own goals). For every open task of the active term:
--   goal = least(game goal, greatest(target, the task's highest personal reward threshold))
-- so the tile never closes before one player can reach its top personal reward.
-- The game's goal is remembered the first time a task is seen, so target 0 (or a
-- higher target) puts it back. A task whose leading faction already has enough
-- points is then completed by the game's own trigger
-- (landsraad_task_faction_contributions_check_task_completion) via a no-op update,
-- exactly as the next contribution would.
-- Prints: changed|captured|tasks|min_goal|max_goal|game_goal|raised_for_rewards
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '15s';
CREATE TABLE IF NOT EXISTS ptero_addons.landsraad_goals (
  task_id bigint PRIMARY KEY,
  term_id bigint NOT NULL,
  original_goal integer NOT NULL CHECK (original_goal > 0),
  applied_goal integer,
  applied_at timestamptz
);
DELETE FROM ptero_addons.landsraad_goals g
 WHERE NOT EXISTS (SELECT 1 FROM dune.landsraad_tasks t WHERE t.id = g.task_id);

CREATE TEMP TABLE term ON COMMIT DROP AS
SELECT term_id FROM dune.landsraad_decree_term
 WHERE start_time <= now() AND now() < end_time AND winning_faction_id IS NULL
 ORDER BY term_id DESC LIMIT 1;

INSERT INTO ptero_addons.landsraad_goals (task_id, term_id, original_goal)
SELECT t.id, t.term_id, t.goal_amount FROM dune.landsraad_tasks t JOIN term USING (term_id)
 WHERE t.goal_amount > 0
ON CONFLICT (task_id) DO NOTHING;

CREATE TEMP TABLE want ON COMMIT DROP AS
SELECT t.id, g.original_goal, top.threshold,
       CASE WHEN :target = 0 THEN g.original_goal
            ELSE least(g.original_goal::bigint, greatest(:target::bigint, coalesce(top.threshold, 0)))::integer END AS goal
  FROM dune.landsraad_tasks t
  JOIN term USING (term_id)
  JOIN ptero_addons.landsraad_goals g ON g.task_id = t.id
  LEFT JOIN LATERAL (SELECT max(r.threshold)::bigint AS threshold FROM dune.landsraad_task_rewards r
                      WHERE r.task_id = t.id) top ON true
 WHERE NOT t.completed AND t.winning_faction_id IS NULL;

WITH u AS (
  UPDATE dune.landsraad_tasks t SET goal_amount = w.goal
    FROM want w WHERE t.id = w.id AND t.goal_amount IS DISTINCT FROM w.goal
  RETURNING t.id, t.goal_amount
), g AS (
  UPDATE ptero_addons.landsraad_goals g SET applied_goal = u.goal_amount, applied_at = now()
    FROM u WHERE g.task_id = u.id RETURNING 1
)
SELECT count(*) AS changed FROM g \gset

-- Let the game's completion trigger see tasks the new goal has already been reached on,
-- highest faction first; stop once a capture has won the term.
CREATE TEMP TABLE nudged (task_id bigint) ON COMMIT DROP;
DO $$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT DISTINCT ON (c.task_id) c.task_id, c.faction_id
      FROM dune.landsraad_task_faction_contributions c
      JOIN dune.landsraad_tasks t ON t.id = c.task_id
      JOIN want w ON w.id = t.id
     WHERE NOT t.completed AND t.winning_faction_id IS NULL AND c.amount >= t.goal_amount
     ORDER BY c.task_id, c.amount DESC, c.faction_id
  LOOP
    EXIT WHEN NOT EXISTS (SELECT 1 FROM dune.landsraad_decree_term d JOIN term USING (term_id)
                           WHERE d.winning_faction_id IS NULL);
    CONTINUE WHEN EXISTS (SELECT 1 FROM dune.landsraad_tasks t
                           WHERE t.id = r.task_id AND (t.completed OR t.winning_faction_id IS NOT NULL));
    UPDATE dune.landsraad_task_faction_contributions SET amount = amount
     WHERE task_id = r.task_id AND faction_id = r.faction_id;
    INSERT INTO nudged VALUES (r.task_id);
  END LOOP;
END $$;
SELECT count(*) AS captured FROM nudged n JOIN dune.landsraad_tasks t ON t.id = n.task_id
 WHERE t.completed OR t.winning_faction_id IS NOT NULL \gset

SELECT CASE WHEN :changed + :captured > 0
            THEN pg_notify('landsraad_notify_channel', 'progress_updated#{"changed":true}') END;

SELECT :changed, :captured, count(*), coalesce(min(goal), 0), coalesce(max(goal), 0),
       coalesce(max(original_goal), 0), count(*) FILTER (WHERE :target > 0 AND threshold > :target AND goal > :target)
  FROM want;
COMMIT;
