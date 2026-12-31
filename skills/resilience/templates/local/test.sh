#!/usr/bin/env bash
# Runs the failure tests. The environment has to be up (./resilience/up.sh).
#   ./resilience/test.sh                   all scenarios, recreating the data between them
#   ./resilience/test.sh --all             all scenarios and all flows
#   ./resilience/test.sh http-latency      only this one (accepts several names)
#   ./resilience/test.sh --list            lists the scenarios
#   ./resilience/test.sh --flow NAME       long flow: every step and failure of flows/NAME.yaml, baseline first
#        [--level full] [text ...]         more failures per step · only the scenarios whose name contains the text
#   ./resilience/test.sh --no-reset ...    does not recreate the data between scenarios (faster; one may affect the next)
#   ./resilience/test.sh --quiet ...       progress goes to a log; prints only the summary and what did not hold
# Exit: 0 = held against everything · 1 = some hypothesis refuted · 2 = some test did not run properly
# The results of the last run are in results/last.tsv (test, verdict, report, time).
set -euo pipefail
cd "$(dirname "$0")"

usage() { sed -n '2,11p' "$0"; exit 2; }
reset=1
all=0
quiet=0
flow=""
level=essential
names=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    --list) for f in scenarios/*.yaml; do [ -f "$f" ] && basename "$f" .yaml; done
            for f in flows/*.yaml; do [ -f "$f" ] && echo "--flow $(basename "$f" .yaml)"; done; exit 0 ;;
    --all) all=1 ;;
    --quiet) quiet=1 ;;
    --no-reset) reset=0 ;;
    --flow) [ "$#" -gt 1 ] || usage; flow="$(basename "$2" .yaml)"; shift ;;
    --level) [ "$#" -gt 1 ] || usage; level="$2"; shift ;;
    -*) usage ;;
    *) names+=("$(basename "$1" .yaml)") ;;
  esac
  shift
done
if [ "$all" -eq 1 ] && { [ -n "$flow" ] || [ "${#names[@]}" -gt 0 ]; }; then usage; fi

stamp="$(date +%Y%m%d-%H%M%S)"
log="results/$stamp.log"
notes=""
wanted=()
# Generated on every run: the scenarios never drift from the flow.
add_flow() {
  local text f n keep w
  if ! text="$(python3 bin/chaos.py flow expand "flows/$1.yaml" --out "scenarios/$1" --level "$level")"; then
    echo "$text" >&2
    exit 2
  fi
  if [ "$quiet" -eq 1 ]; then notes="$notes$text
"; else echo "$text"; fi
  for f in "scenarios/$1"/*.yaml; do
    n="$(basename "$f" .yaml)"
    keep=0
    case "$n" in *-00-baseline) keep=1 ;; esac             # without the baseline the others prove nothing
    if [ "${#wanted[@]}" -eq 0 ]; then keep=1; fi
    for w in "${wanted[@]+"${wanted[@]}"}"; do case "$n" in *"$w"*) keep=1 ;; esac; done
    if [ "$keep" -eq 1 ]; then names+=("$1/$n"); fi
  done
}
if [ -n "$flow" ]; then
  if [ ! -f "flows/$flow.yaml" ]; then echo "Flow does not exist: $flow (see --list)" >&2; exit 2; fi
  wanted=("${names[@]+"${names[@]}"}")
  names=()
  add_flow "$flow"
elif [ "${#names[@]}" -eq 0 ]; then
  for f in scenarios/*.yaml; do [ -f "$f" ] && names+=("$(basename "$f" .yaml)"); done
  if [ "$all" -eq 1 ]; then
    for f in flows/*.yaml; do if [ -f "$f" ]; then add_flow "$(basename "$f" .yaml)"; fi; done
  fi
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

# A run that was killed may have left a failure on. Before looking at the app, which may be what it stopped.
undo_leftovers() { python3 bin/chaos.py cleanup --quiet 2>&1 || true; }      # if it cannot, the scenario refuses to run
leftovers="$(undo_leftovers)"
if [ -n "$leftovers" ]; then echo "$leftovers" >&2; fi

health="$(docker inspect -f '{{.State.Health.Status}}' chaos-app 2>/dev/null || true)"
if [ "$health" != "healthy" ]; then
  echo "The app is not up (state: ${health:-stopped}). Run first: ./resilience/up.sh" >&2
  exit 2
fi

# A scenario with "instances: 2" needs chaos-app-2; in the others it would do work that nobody expects.
second() { docker inspect -f '{{.State.Health.Status}}' chaos-app-2 2>/dev/null || true; }
wants_two() { grep -Eq '^instances: *2' "scenarios/$1.yaml"; }
wrong_instances() { if wants_two "$1"; then [ "$(second)" != "healthy" ]; else [ -n "$(second)" ]; fi; }
if [ "$reset" -eq 0 ]; then
  for n in "${names[@]}"; do
    if wrong_instances "$n"; then
      state="$(second)"
      echo "$n needs $(if wants_two "$n"; then echo two instances; else echo one instance; fi) and chaos-app-2 is ${state:-not running}. Run without --no-reset" >&2
      exit 2
    fi
  done
fi

mkdir -p results
if [ "$quiet" -eq 1 ]; then printf '%s' "$notes" >"$log"; fi
say() { if [ "$quiet" -eq 1 ]; then echo "$@" >>"$log"; else echo "$@"; fi; }
worst=0
held=0
summary=""
unmatched=""
last="results/last.tsv"
: >"$last"
dirty=0
current=""
broken=""
# A flow repeated on old data would find the messages already processed: it always starts clean. From then on each of its
# scenarios has its own message, so the environment is recreated only when the previous one may have left something behind.
for n in "${names[@]}"; do
  case "$n" in */*) group="${n%%/*}" ;; *) group="" ;; esac
  if [ -n "$group" ] && [ "$group" = "$broken" ]; then continue; fi
  if [ "$group" != "$current" ]; then dirty=1; current="$group"; fi     # the first plain scenario uses what is up
  if wrong_instances "$n"; then dirty=1; fi
  if [ "$dirty" -eq 1 ] && [ "$reset" -eq 1 ]; then
    say "-- recreating the environment before $n"
    two=()
    if wants_two "$n"; then two=(--two); fi
    if ! ./up.sh --fresh "${two[@]+"${two[@]}"}" >"results/$stamp-up.log" 2>&1 </dev/null; then
      echo "Could not recreate the environment. See resilience/results/$stamp-up.log" >&2
      exit 2
    fi
  fi
  dirty=1
  say "== $n"
  leftovers="$(undo_leftovers)"
  if [ -n "$leftovers" ]; then say "$leftovers"; fi
  out="results/$stamp-${n##*/}.md"
  code=0
  if [ "$quiet" -eq 1 ]; then
    python3 bin/chaos.py scenario run "scenarios/$n.yaml" --format markdown --output "$out" >>"$log" 2>&1 || code=$?
  else
    python3 bin/chaos.py scenario run "scenarios/$n.yaml" --format markdown --output "$out" || code=$?
  fi
  case "$code" in
    0) verdict="HELD" ;;
    1) verdict="REFUTED"
       # chaos.py also returns 1 when it could not check or inject: that is a problem in the test.
       if grep -q '^\*\*SILENT SUCCESS' "$out"; then verdict="SILENT SUCCESS"
       elif grep -qE "was never injected|was not injected" "$out"; then       # first: nothing else in the report counts without the fault
         verdict="INCONCLUSIVE"; code=2
       elif grep '^- did not recover' "$out" | grep -qv 'not verified:'; then :      # the service stayed down: checks that need it fail too
       elif grep -q "not verified:" "$out"; then
         verdict="INCONCLUSIVE"; code=2
       fi ;;
    *) verdict="DID NOT RUN"; code=2
       if [ -f "$out" ] && grep -q '^\*\*INCONCLUSIVE' "$out"; then verdict="INCONCLUSIVE"; fi ;;
  esac
  printf '%s\t%s\t%s\t%s\n' "$n" "$verdict" "resilience/$out" "$(date '+%Y-%m-%d %H:%M')" >>"$last"
  if [ -n "$group" ] && [ "$code" -lt 2 ] && ! grep -q '^- not settled' "$out"; then dirty=0; fi
  # Before the environment is recreated, which clears WireMock's journal.
  unmatched="$unmatched$(python3 bin/chaos.py unmatched 2>/dev/null || true)
"
  # Reasons for the verdict, so there is no need to open the report.
  reasons=""
  if [ "$code" -ne 0 ] && [ -f "$out" ]; then reasons="$(sed -n '/^## Verdict/,$p' "$out" | grep '^- ' || true)"; fi
  if [ -n "$reasons" ] && [ "$quiet" -eq 0 ]; then echo "$reasons"; fi
  if [ "$code" -gt "$worst" ]; then worst=$code; fi
  if [ "$code" -eq 0 ]; then held=$((held + 1)); fi
  if [ "$quiet" -eq 0 ] || [ "$code" -ne 0 ]; then
    summary="$summary$(printf '%-14s %-40s resilience/%s' "$verdict" "${n##*/}" "$out")
"
    if [ "$quiet" -eq 1 ] && [ -n "$reasons" ]; then
      summary="$summary$(echo "$reasons" | sed -n '1,3s/^/    /p')
"
    fi
  fi
  case "$n" in */*-00-baseline)
    if [ "$code" -ne 0 ]; then
      echo "The flow does not work even without a failure: nothing else of it was run. Check the message, the stubs and the effects in flows/$group.yaml" >&2
      broken="$group"
    fi ;;
  esac
done

echo
echo "Summary"
printf '%s' "$summary"
if [ "$quiet" -eq 1 ]; then printf '%-14s %s test(s)\n' "HELD" "$held"; fi
unmatched="$(printf '%s' "$unmatched" | sort -u | sed '/^$/d')"
if [ -n "$unmatched" ]; then
  echo
  echo "Calls without a stub (WireMock answered 404; create one in wiremock/mappings/ok/):"
  printf '%s\n' "$unmatched" | sed 's/^/  /'
fi
if [ "$quiet" -eq 1 ]; then echo "Progress: resilience/$log"; fi
exit "$worst"
