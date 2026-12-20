#!/bin/sh
# a test database in .pg/, on a socket in /tmp, port 54330, with the Postgres from the pgserver dev package
cd "$(dirname "$0")/.." || exit 1
B=$(uv run python -c "import pgserver, pathlib; print(pathlib.Path(pgserver.__file__).parent / 'pginstall' / 'bin')")
[ -d .pg ] || "$B/initdb" -D .pg -U postgres --auth=trust >/dev/null
"$B/pg_ctl" -D .pg -o "-p 54330 -k /tmp" -l .pg/server.log status >/dev/null ||
  "$B/pg_ctl" -D .pg -o "-p 54330 -k /tmp" -l .pg/server.log -w start >/dev/null
"$B/psql" -h /tmp -p 54330 -U postgres -tc "select 1 from pg_database where datname='promoreel_test'" |
  grep -q 1 || "$B/createdb" -h /tmp -p 54330 -U postgres promoreel_test
echo 'export PROMOREEL_TEST_DATABASE_URL="postgresql://postgres@/promoreel_test?host=/tmp&port=54330"'
