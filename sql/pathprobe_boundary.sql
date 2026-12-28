-- Experimental boundary API; do not modify the released extension SQL.
LOAD 'pathprobe';
CREATE FUNCTION pg_temp.boundary(query text, capture boolean)
RETURNS text AS 'pathprobe', 'pathprobe_boundary_json'
LANGUAGE C STRICT VOLATILE PARALLEL UNSAFE;
SET max_parallel_workers_per_gather = 0;
SET enable_seqscan = off;
CREATE TEMP TABLE boundary_t(a int PRIMARY KEY, b int);
INSERT INTO boundary_t SELECT g, g % 10 FROM generate_series(1,1000) g;
ANALYZE boundary_t;
CREATE TEMP TABLE boundary_results AS
SELECT pg_temp.boundary('SELECT b FROM boundary_t WHERE a = 42',true)::jsonb AS observed,
       pg_temp.boundary('SELECT b FROM boundary_t WHERE a = 42',false)::jsonb AS control;
SELECT observed->>'schema' = 'pathprobe.boundary.raw/0.1' AS schema_ok,
       observed->'plan' = control->'plan' AS plan_equal,
       control->'events' = '[]'::jsonb AS disabled_empty,
       jsonb_array_length(observed->'events') > 0 AS observed_nonempty
FROM boundary_results;
SELECT bool_and(coalesce(jsonb_typeof(e->'before'->'regular') = 'array'
                AND jsonb_typeof(e->'before'->'partial') = 'array'
                AND jsonb_typeof(e->'after'->'regular') = 'array'
                AND jsonb_typeof(e->'after'->'partial') = 'array', false)) AS arrays_ok,
       bool_and((e ? 'candidate') = (e->>'operation' IN ('add_path','add_partial_path'))) AS candidates_ok,
       bool_or((e->'candidate'->>'disabled_nodes')::int > 0) AS disabled_observed
FROM boundary_results, jsonb_array_elements(observed->'events') AS e;
-- Verify a rejected input does not prevent a later observation.
SELECT pg_temp.boundary('DELETE FROM boundary_t',true);
SELECT jsonb_array_length(pg_temp.boundary('SELECT b FROM boundary_t WHERE a = 42',true)::jsonb->'events') > 0 AS recovery_ok;
SELECT b FROM boundary_t WHERE a = 42;
-- Partial paths on a regular table, and a join reaching upper relations.
RESET enable_seqscan;
SET max_parallel_workers_per_gather = 2;
SET min_parallel_table_scan_size = 0;
SET min_parallel_index_scan_size = 0;
SET parallel_setup_cost = 0;
SET parallel_tuple_cost = 0;
CREATE TABLE boundary_parallel_t(a int PRIMARY KEY, b int);
INSERT INTO boundary_parallel_t SELECT g,g%10 FROM generate_series(1,10000) g;
ANALYZE boundary_parallel_t;
WITH capture AS MATERIALIZED (
  SELECT pg_temp.boundary('SELECT sum(a) FROM boundary_parallel_t',true)::jsonb AS j
)
SELECT count(*) FILTER (WHERE e->>'operation' = 'add_partial_path') > 0 AS partial_seen,
       bool_or(jsonb_array_length(e->'after'->'partial') > 0) AS partial_nonempty
FROM capture, jsonb_array_elements(j->'events') AS e;
SET max_parallel_workers_per_gather = 0;
WITH capture AS MATERIALIZED (
  SELECT pg_temp.boundary('SELECT sum(t.a) FROM boundary_t t JOIN boundary_parallel_t p USING(a)',true)::jsonb AS j
)
SELECT bool_or(jsonb_array_length(e->'before'->'context'->'relids') > 1) AS join_seen,
       bool_or(e->'before'->'context'->>'kind' = '4') AS upper_seen
FROM capture, jsonb_array_elements(j->'events') AS e;
SELECT sum(t.a) FROM boundary_t t JOIN boundary_parallel_t p USING(a);
DROP TABLE boundary_parallel_t;
-- Both APIs must agree with the JSON-only call, including after an error.
CREATE FUNCTION pg_temp.boundary_bytes(text) RETURNS bytea
AS 'pathprobe', 'pathprobe_boundary_binary' LANGUAGE C STRICT VOLATILE PARALLEL UNSAFE;
CREATE FUNCTION pg_temp.boundary_pair(text, OUT trace bytea, OUT raw_json text)
AS 'pathprobe', 'pathprobe_boundary_capture' LANGUAGE C STRICT VOLATILE PARALLEL UNSAFE;
DO $$
DECLARE
    q text := 'SELECT b FROM boundary_t WHERE a = 42';
    wide text := 'SELECT ' || (SELECT string_agg('a + ' || i, ',') FROM generate_series(1,20) i)
                 || ' FROM boundary_t';
    pair record;
BEGIN
    BEGIN
        PERFORM pg_temp.boundary_bytes(wide);
        RAISE EXCEPTION 'expected projection limit';
    EXCEPTION WHEN program_limit_exceeded THEN
        NULL;
    END;
    IF jsonb_array_length(pg_temp.boundary(wide,true)::jsonb->'events') = 0 THEN
        RAISE EXCEPTION 'empty fallback';
    END IF;
    SELECT * INTO STRICT pair FROM pg_temp.boundary_pair(q);
    IF substring(pair.trace FROM 1 FOR 8) <> convert_to('PPBND001','UTF8')
       OR (octet_length(pair.trace) - 40) % 176 <> 0
       OR pair.trace IS DISTINCT FROM pg_temp.boundary_bytes(q)
       OR pair.raw_json IS DISTINCT FROM pg_temp.boundary(q,true) THEN
        RAISE EXCEPTION 'inconsistent binary or JSON result';
    END IF;
END $$;
