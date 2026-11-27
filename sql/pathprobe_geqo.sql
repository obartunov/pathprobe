-- The observer must leave the core join-search dispatch alone.
-- Use a fresh backend (no pathprobe in shared/session preload libraries).
SET geqo = on;
SET geqo_threshold = 2;
SET geqo_pool_size = 4;
SET geqo_generations = 2;
SET geqo_seed = 0;
SET join_collapse_limit = 12;
SET from_collapse_limit = 12;
SET max_parallel_workers_per_gather = 0;
SET enable_self_join_elimination = off;
CREATE TEMP TABLE geqo_w(a int PRIMARY KEY);
INSERT INTO geqo_w SELECT g FROM generate_series(1,30) g;
ANALYZE geqo_w;
CREATE FUNCTION pg_temp.geqo_plan() RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE p json;
BEGIN
  EXECUTE 'EXPLAIN (FORMAT JSON, COSTS OFF) SELECT count(*) FROM geqo_w r0, geqo_w r1, geqo_w r2, geqo_w r3, geqo_w r4, geqo_w r5, geqo_w r6' INTO p;
  RETURN p::jsonb;
END$$;
CREATE TEMP TABLE geqo_control AS SELECT pg_temp.geqo_plan() AS plan;
SET geqo = off;
CREATE TEMP TABLE standard_control AS SELECT pg_temp.geqo_plan() AS plan;
-- A negative control: the workload must distinguish the two algorithms.
SELECT g.plan <> s.plan AS distinct_geqo_control FROM geqo_control g, standard_control s;
SET geqo = on;
LOAD 'pathprobe';
SELECT plan = pg_temp.geqo_plan() AS geqo_after_load FROM geqo_control;
SET pathprobe.enable_probe2 = off;
SELECT plan = pg_temp.geqo_plan() AS geqo_probe2_off FROM geqo_control;
SET geqo = off;
SELECT plan = pg_temp.geqo_plan() AS standard_after_load FROM standard_control;
