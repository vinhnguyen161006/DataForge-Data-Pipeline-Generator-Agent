#!/bin/bash
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v publisher_password="$PUBLISHER_PASSWORD" \
  -v reader_password="$METABASE_READER_PASSWORD" \
  -v metabase_password="$METABASE_DB_PASSWORD" <<-'SQL'
  CREATE ROLE publisher LOGIN PASSWORD :'publisher_password';
  CREATE ROLE metabase_reader LOGIN PASSWORD :'reader_password';
  CREATE ROLE metabase LOGIN PASSWORD :'metabase_password';
  CREATE DATABASE metabase OWNER metabase;
  CREATE DATABASE warehouse OWNER publisher;
  REVOKE ALL ON DATABASE warehouse FROM PUBLIC;
  GRANT CONNECT ON DATABASE warehouse TO metabase_reader;
SQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname warehouse <<-'SQL'
  REVOKE CREATE ON SCHEMA public FROM PUBLIC;
  ALTER DEFAULT PRIVILEGES FOR ROLE publisher GRANT USAGE ON SCHEMAS TO metabase_reader;
  ALTER DEFAULT PRIVILEGES FOR ROLE publisher GRANT SELECT ON TABLES TO metabase_reader;
SQL
