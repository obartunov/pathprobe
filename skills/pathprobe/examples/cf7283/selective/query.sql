SELECT s.oid, t.oid
FROM pg_catalog.pg_class s
LEFT JOIN (
    WITH c AS (SELECT oid FROM pg_catalog.pg_type)
    SELECT * FROM c
) t ON t.oid = s.reltype WHERE s.relname = 'pg_class'