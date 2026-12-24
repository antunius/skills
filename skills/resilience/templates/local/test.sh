#!/usr/bin/env bash
# Runs the failure tests. The environment has to be up (./resilience/up.sh).
#   ./resilience/test.sh                   all scenarios, recreating the data between them
#   ./resilience/test.sh http-latency      only this one (accepts several names)
#   ./resilience/test.sh --list            lists the scenarios
#   ./resilience/test.sh --flow NAME       long flow: every step and failure of flows/NAME.yaml, baseline first
#        [--level full] [text ...]         more failures per step · only the scenarios whose name contains the text
#   ./resilience/test.sh --no-reset ...    does not recreate the data between scenarios (faster; one may affect the next)
# Exit: 0 = held against everything · 1 = some hypothesis refuted · 2 = some test did not run properly
set -euo pipefail
cd "$(dirname "$0")"

usage() { sed -n '2,9p' "$0"; exit 2; }
reset=1
flow=""
level=essential
names=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --list) for f in scenarios/*.yaml; do [ -f "$f" ] && basename "$f" .yaml; done
            for f in flows/*.yaml; do [ -f "$f" ] && echo "--flow $(basename "$f" .yaml)"; done; exit 0 ;;
    --no-reset) reset=0 ;;
    --flow) [ "$#" -gt 1 ] || usage; flow="$(basename "$2" .yaml)"; shift ;;
    --level) [ "$#" -gt 1 ] || usage; level="$2"; shift ;;
    -*) usage ;;
    *) names+=("$(basename "$1" .yaml)") ;;
  esac
  shift
done
if [ -n "$flow" ]; then
  if [ ! -f "flows/$flow.yaml" ]; then echo "Flow does not exist: $flow (see --list)" >&2; exit 2; fi
  # Generated on every run: the scenarios never drift from the flow.
  python3 bin/chaos.py flow expand "flows/$flow.yaml" --out "scenarios/$flow" --level "$level" || exit 2
  wanted=("${names[@]+"${names[@]}"}")
  names=()
  for f in "scenarios/$flow"/*.yaml; do
    n="$(basename "$f" .yaml)"
    keep=0
    case "$n" in *-00-baseline) keep=1 ;; esac             # without the baseline the others prove nothing
    if [ "${#wanted[@]}" -eq 0 ]; then keep=1; fi
    for w in "${wanted[@]+"${wanted[@]}"}"; do case "$n" in *"$w"*) keep=1 ;; esac; done
    if [ "$keep" -eq 1 ]; then names+=("$flow/$n"); fi
  done
fi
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
dirty=0
# A flow repeated on old data would find the messages already processed: it always starts clean. From then on each of its
# scenarios has its own message, so the environment is recreated only when the previous one may have left something behind.
if [ -n "$flow" ]; then dirty=1; fi
for n in "${names[@]}"; do
  if [ "$dirty" -eq 1 ] && [ "$reset" -eq 1 ]; then
    echo "-- recreating the environment before $n"
    if ! ./up.sh --fresh >"results/$stamp-up.log" 2>&1 </dev/null; then
      echo "Could not recreate the environment. See resilience/results/$stamp-up.log" >&2
      exit 2
    fi
  fi
  dirty=1
  echo "== $n"
  out="results/$stamp-${n##*/}.md"
  code=0
  python3 bin/chaos.py scenario run "scenarios/$n.yaml" --format markdown --output "$out" || code=$?
  case "$code" in
    0) verdict="HELD" ;;
    1) verdict="REFUTED"
       # chaos.py also returns 1 when it could not check or inject: that is a problem in the test.
       if grep -q '^\*\*SILENT SUCCESS' "$out"; then verdict="SILENT SUCCESS"
       elif grep -qE "not verified:|was never injected|was not injected" "$out"; then
         verdict="INCONCLUSIVE"; code=2
       fi ;;
    *) verdict="DID NOT RUN"; code=2
       if [ -f "$out" ] && grep -q '^\*\*INCONCLUSIVE' "$out"; then verdict="INCONCLUSIVE"; fi ;;
  esac
  if [ -n "$flow" ] && [ "$code" -lt 2 ] && ! grep -q '^- not settled' "$out"; then dirty=0; fi
  # Reasons for the verdict, so there is no need to open the report.
  if [ "$code" -ne 0 ] && [ -f "$out" ]; then sed -n '/^## Verdict/,$p' "$out" | grep '^- ' || true; fi
  if [ "$code" -gt "$worst" ]; then worst=$code; fi
  summary="$summary$(printf '%-14s %-40s resilience/%s' "$verdict" "${n##*/}" "$out")
"
  case "$n" in */*-00-baseline)
    if [ "$code" -ne 0 ]; then
      echo "The flow does not work even without a failure: nothing else was run. Check the message, the stubs and the effects in flows/$flow.yaml" >&2
      break
    fi ;;
  esac
done

echo
echo "Summary"
printf '%s' "$summary"
exit "$worst"
