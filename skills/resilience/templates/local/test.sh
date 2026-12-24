#!/usr/bin/env bash
# Runs the failure tests. The environment has to be up (./resilience/up.sh).
#   ./resilience/test.sh                   all scenarios, recreating the data between them
#   ./resilience/test.sh http-latency      only this one (accepts several names)
#   ./resilience/test.sh --list            lists the scenarios
#   ./resilience/test.sh --no-reset ...    does not recreate the data between scenarios (faster; one may affect the next)
# Exit: 0 = held against everything · 1 = some hypothesis refuted · 2 = some test did not run properly
set -euo pipefail
cd "$(dirname "$0")"

reset=1
names=()
for arg in "$@"; do
  case "$arg" in
    --list) for f in scenarios/*.yaml; do [ -f "$f" ] && basename "$f" .yaml; done; exit 0 ;;
    --no-reset) reset=0 ;;
    -*) sed -n '2,7p' "$0"; exit 2 ;;
    *) names+=("$(basename "$arg" .yaml)") ;;
  esac
done
if [ "${#names[@]}" -eq 0 ]; then
  for f in scenarios/*.yaml; do [ -f "$f" ] && names+=("$(basename "$f" .yaml)"); done
fi
if [ "${#names[@]}" -eq 0 ]; then echo "No scenario in resilience/scenarios/" >&2; exit 2; fi
for n in "${names[@]}"; do
  if [ ! -f "scenarios/$n.yaml" ]; then echo "Scenario does not exist: $n (see --list)" >&2; exit 2; fi
done

# Checks all of them before starting: a writing mistake must not show up halfway through the run.
invalid=0
for n in "${names[@]}"; do
  if ! problems="$(python3 bin/chaos.py scenario validate "scenarios/$n.yaml" 2>&1)"; then
    echo "$problems" >&2
    invalid=1
  fi
done
if [ "$invalid" -eq 1 ]; then echo "Fix the scenarios above. Nothing was executed." >&2; exit 2; fi

health="$(docker inspect -f '{{.State.Health.Status}}' chaos-app 2>/dev/null || true)"
if [ "$health" != "healthy" ]; then
  echo "The app is not up (state: ${health:-stopped}). Run first: ./resilience/up.sh" >&2
  exit 2
fi

mkdir -p results
stamp="$(date +%Y%m%d-%H%M%S)"
worst=0
summary=""
first=1
for n in "${names[@]}"; do
  if [ "$first" -eq 0 ] && [ "$reset" -eq 1 ]; then
    echo "-- recreating the environment before $n"
    if ! ./up.sh --fresh >"results/$stamp-up.log" 2>&1; then
      echo "Could not recreate the environment. See resilience/results/$stamp-up.log" >&2
      exit 2
    fi
  fi
  first=0
  echo "== $n"
  out="results/$stamp-$n.md"
  code=0
  python3 bin/chaos.py scenario run "scenarios/$n.yaml" --format markdown --output "$out" || code=$?
  case "$code" in
    0) verdict="HELD" ;;
    1) verdict="REFUTED"
       # chaos.py also returns 1 when it could not check or inject: that is a problem in the test.
       if grep -qE "not verified:|was never injected|was not injected" "$out"; then
         verdict="INCONCLUSIVE"; code=2
       fi ;;
    *) verdict="DID NOT RUN"; code=2 ;;
  esac
  # Reasons for the verdict, so there is no need to open the report.
  if [ "$code" -ne 0 ] && [ -f "$out" ]; then sed -n '/^## Verdict/,$p' "$out" | grep '^- ' || true; fi
  if [ "$code" -gt "$worst" ]; then worst=$code; fi
  summary="$summary$(printf '%-14s %-32s resilience/%s' "$verdict" "$n" "$out")
"
done

echo
echo "Summary"
printf '%s' "$summary"
exit "$worst"
