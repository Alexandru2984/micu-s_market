\set ON_ERROR_STOP on

BEGIN;

ALTER DATABASE :"database_name" OWNER TO :"migration_role";

SELECT format('ALTER TABLE %I.%I OWNER TO %I;', n.nspname, c.relname, :'migration_role')
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relkind IN ('r', 'p')
  AND pg_get_userbyid(c.relowner) = :'legacy_role'
ORDER BY c.oid
\gexec

SELECT format('ALTER SEQUENCE %I.%I OWNER TO %I;', n.nspname, c.relname, :'migration_role')
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relkind = 'S'
  AND pg_get_userbyid(c.relowner) = :'legacy_role'
ORDER BY c.oid
\gexec

-- Keep pre-cutover processes functional until their DB configuration switches.
-- revoke-legacy-runtime.sql removes this temporary compatibility bridge.
GRANT CONNECT ON DATABASE :"database_name" TO :"legacy_role";
GRANT USAGE ON SCHEMA public TO :"legacy_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"legacy_role";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"legacy_role";
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO :"legacy_role";

COMMIT;

\ir runtime-privileges.sql
