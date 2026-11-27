-- Experimental local registration, not an extension upgrade or release.
CREATE FUNCTION pathprobe_boundary_json(query text, capture boolean DEFAULT true)
RETURNS text AS 'pathprobe', 'pathprobe_boundary_json'
LANGUAGE C STRICT VOLATILE PARALLEL UNSAFE;
REVOKE ALL ON FUNCTION pathprobe_boundary_json(text, boolean) FROM PUBLIC;
