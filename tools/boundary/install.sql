-- Optional V2 API. Use a trusted schema in a dedicated lab, as a superuser.
-- Re-running this script updates the old experimental JSON registration.
CREATE OR REPLACE FUNCTION pathprobe_boundary_binary(query text)
RETURNS bytea AS 'pathprobe', 'pathprobe_boundary_binary'
LANGUAGE C STRICT VOLATILE PARALLEL UNSAFE;
CREATE OR REPLACE FUNCTION pathprobe_boundary_layout()
RETURNS text AS 'pathprobe', 'pathprobe_boundary_layout'
LANGUAGE C STABLE PARALLEL RESTRICTED;
CREATE OR REPLACE FUNCTION pathprobe_boundary_capture(query text, OUT trace bytea, OUT raw_json text)
RETURNS record AS 'pathprobe', 'pathprobe_boundary_capture'
LANGUAGE C STRICT VOLATILE PARALLEL UNSAFE;
CREATE OR REPLACE FUNCTION pathprobe_boundary_json(query text, capture boolean DEFAULT true)
RETURNS text AS 'pathprobe', 'pathprobe_boundary_json'
LANGUAGE C STRICT VOLATILE PARALLEL UNSAFE;
REVOKE ALL ON FUNCTION pathprobe_boundary_binary(text), pathprobe_boundary_layout(),
  pathprobe_boundary_capture(text), pathprobe_boundary_json(text,boolean) FROM PUBLIC;
