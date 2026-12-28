#!/usr/bin/env bash
# The project after a first run of the skill: resilience/ with tests, results and the registry of what was analyzed.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
skill="$here/../.."
cp -R "$skill/scripts/assets/sample_repo/." .
rm -rf src/test
mkdir -p resilience/bin resilience/results
sed -i.bak '/^<!--.*-->$/d' pom.xml && rm pom.xml.bak      # the note about being a sample would send the audit elsewhere
cp -R "$here/../java-returning-no-change/files/." .
cp "$skill"/templates/local/up.sh "$skill"/templates/local/test.sh "$skill"/templates/local/down.sh resilience/
cp "$skill"/templates/docker-compose.chaos.yaml "$skill"/templates/docker-compose.app.yaml "$skill"/templates/toxiproxy.json \
  "$skill"/templates/Dockerfile.chaos "$skill"/templates/Dockerfile.chaos.dockerignore resilience/
mkdir -p resilience/wiremock/mappings/ok
cp "$skill/templates/local/gitignore" resilience/.gitignore
cp "$skill"/scripts/chaos.py "$skill"/scripts/flow_plan.py "$skill"/scripts/res_yaml.py resilience/bin/
chmod +x resilience/*.sh
state() { PYTHONDONTWRITEBYTECODE=1 python3 "$skill/scripts/state.py" "$@" >/dev/null; }
commit() { git add -A; git -c user.name=eval -c user.email=eval@example.com -c commit.gpgsign=false commit -qm "$1"; }
git init -q .
commit "Service"
state register . --test resilience/scenarios/duplicate-request.yaml --covers OrderController.create --finding R1
state register . --test resilience/scenarios/payment-duplicate-message.yaml --covers PaymentListener.on --finding R2
state register . --test resilience/scenarios/shipment-mongo-down.yaml --covers ShipmentListener.on --finding R3
printf 'duplicate-request\tREFUTED\tresilience/results/a.md\t2026-12-20 10:00\npayment-duplicate-message\tREFUTED\tresilience/results/b.md\t2026-12-20 10:02\nshipment-mongo-down\tHELD\tresilience/results/c.md\t2026-12-20 10:04\n' > resilience/results/last.tsv
state save . --skip 'OrderController.create=step by step still to be written' --skip 'ShipmentListener.on=step by step still to be written'
commit "Resilience tests"
