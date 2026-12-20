#!/bin/sh
# The demo on this laptop: its own database (promoreel_meeting on dev/pg.sh's Postgres), seeded once
# by dev/demo.py, then the app on http://localhost:8140 and dev/owner.py on :8142. Ctrl-C stops both.
#
#   dev/demo.sh --video PATH.mp4            first run: makes the database and seeds it
#   dev/demo.sh                             later runs: the same database, servers only
#   dev/demo.sh --reset --video PATH.mp4    asks, then drops it and seeds afresh (passkeys lost)
#
# The seed's output (passkey links, the owner key) is kept in .demo/seed.txt.
cd "$(dirname "$0")/.." || exit 1
# .env (git-ignored) holds this laptop's secrets, e.g. PROMOREEL_STRIPE_SECRET_KEY for cards
if [ -f .env ]; then set -a; . ./.env; set +a; fi
reset= video=
while [ $# -gt 0 ]; do
  case $1 in
    --reset) reset=1 ;;
    --video) video=$2; shift ;;
    *) echo "usage: dev/demo.sh [--reset] [--video PATH.mp4]" >&2; exit 2 ;;
  esac
  shift
done

eval "$(dev/pg.sh)"
B=$(uv run python -c "import pgserver, pathlib; print(pathlib.Path(pgserver.__file__).parent / 'pginstall' / 'bin')")
DB=${DEMO_DB:-promoreel_meeting}
export PROMOREEL_DATABASE_URL="postgresql://postgres@/$DB?host=/tmp&port=54330"
export PROMOREEL_ORIGIN=http://localhost:8140
export PROMOREEL_MEDIA_DIR=.demo/$DB/media
seed=.demo/$DB/seed.txt

if [ -n "$reset" ]; then
  printf 'Drop %s and every passkey registered on it? [y/N] ' "$DB"
  read -r yes
  [ "$yes" = y ] || { echo "kept; run without --reset to start the servers"; exit 1; }
  "$B/dropdb" -h /tmp -p 54330 -U postgres --if-exists --force "$DB" || exit 1
  rm -rf ".demo/$DB"
fi
if [ ! -f "$seed" ]; then
  [ -n "$video" ] || { echo "error: not seeded yet: give --video PATH.mp4" >&2; exit 2; }
  "$B/psql" -h /tmp -p 54330 -U postgres -tc "select 1 from pg_database where datname='$DB'" |
    grep -q 1 || "$B/createdb" -h /tmp -p 54330 -U postgres "$DB" || exit 1
  mkdir -p ".demo/$DB"
  if ! uv run python dev/demo.py --video "$video" > "$seed.tmp"; then
    rm -f "$seed.tmp"
    echo "(a database seeded before this script kept no key: run with --reset)" >&2
    exit 1
  fi
  mv "$seed.tmp" "$seed"
fi
cat "$seed"
echo "test screen: open $PROMOREEL_ORIGIN/screen and enter its code on Front counter's Screens tab"
echo "(links last 24 h: uv run python -m promoreel link EMAIL)"

key=$(sed -n "s/^Demo Drug's owner key: //p" "$seed")
uv run uvicorn --factory promoreel.app:from_env --host 127.0.0.1 --port 8140 \
  --timeout-graceful-shutdown 2 &
app=$!
PROMOREEL_URL=$PROMOREEL_ORIGIN OWNER_KEY=$key \
  uv run uvicorn --app-dir dev owner:app --host 0.0.0.0 --port 8142 &
shop=$!
trap 'kill $app $shop 2>/dev/null' INT TERM EXIT
wait
