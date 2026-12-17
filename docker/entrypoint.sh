#!/bin/sh
# Prepare the shared data volume, then run the service as the unprivileged app user.
set -eu

mkdir -p /app/data/chroma
chown -R app:app /app/data

if [ ! -f /app/data/chroma/chroma.sqlite3 ]; then
  if mkdir /app/data/.seeding 2>/dev/null; then
    cp -a /opt/chroma-seed/. /app/data/chroma/
    chown -R app:app /app/data
    rmdir /app/data/.seeding
  else
    i=0
    while [ ! -f /app/data/chroma/chroma.sqlite3 ]; do
      i=$((i + 1))
      if [ "$i" -gt 60 ]; then
        echo "Timed out waiting for the policy index to be copied." >&2
        exit 1
      fi
      sleep 1
    done
  fi
fi

exec gosu app "$@"
