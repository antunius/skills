#!/usr/bin/env bash
# Brings the app and its local dependencies up in Docker, ready for the failure tests.
#   ./resilience/up.sh           bring up (rebuilds what changed)
#   ./resilience/up.sh --fresh   delete this compose's local data first
set -euo pipefail
cd "$(dirname "$0")"
compose() { docker compose -f docker-compose.chaos.yaml -f docker-compose.app.yaml "$@"; }

fresh=0
case "${1:-}" in
  "") ;;
  --fresh) fresh=1 ;;
  *) sed -n '2,4p' "$0"; exit 2 ;;
esac

if ! docker info >/dev/null 2>&1; then
  echo "Docker is not running. Open Docker Desktop (or start the daemon) and try again." >&2
  exit 2
fi

compose config --quiet
if [ "$fresh" -eq 1 ]; then ./down.sh; fi

# Topics exist before the app starts: a consumer subscribed to a missing topic may take minutes to notice it.
if [ -f topics.txt ]; then
  topics="$(sed 's/#.*//' topics.txt | awk 'NF {print $1, ($2 ? $2 : 1)}')"
  if [ -n "$topics" ]; then
    compose up -d kafka
    # ADJUST: container and path of the tools, if it is not the apache/kafka image
    if ! printf '%s\n' "$topics" | docker exec -i chaos-kafka sh -c '
      t="/opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092"; n=0
      until $t --list >/dev/null 2>&1; do n=$((n+1)); [ "$n" -lt 30 ] || { echo "Kafka did not answer" >&2; exit 1; }; sleep 1; done
      names=""
      while read -r name parts; do
        $t --create --if-not-exists --topic "$name" --partitions "$parts" --replication-factor 1 >/dev/null </dev/null &
        names="$names $name"
      done
      wait
      have="$($t --list)"
      for name in $names; do echo "$have" | grep -qxF "$name" || { echo "Topic not created: $name" >&2; exit 1; }; done'
    then
      echo "Could not create the topics in topics.txt" >&2
      exit 1
    fi
    echo "topics.txt applied"
  fi
fi

if ! compose up -d --build --wait app; then
  echo "The app did not come up. Last log lines:" >&2
  compose logs --tail 80 app >&2 || true
  echo "If it is 'port is already allocated', see who uses the port: docker ps" >&2
  exit 1
fi

# seed.sql runs on every start: write it with "on conflict do nothing".
if [ -f seed.sql ]; then
  docker exec -i chaos-postgres psql -q -v ON_ERROR_STOP=1 -U app -d app < seed.sql   # ADJUST: database and user
  echo "seed.sql applied"
fi

echo
echo "App:        http://localhost:8080   (through Toxiproxy)"
echo "WireMock:   http://localhost:8089/__admin"
echo "Test:       ./resilience/test.sh"
echo "Shut down:  ./resilience/down.sh"
