#!/usr/bin/env bash
# Same app as java-kafka-consumer-many-steps: only the request changes.
# The first commit is the base of changes.diff. The graders read that file because the trace is too long: the runner
# cuts its middle out, and the tests written by Claude are in it.
set -eu
cp -R "$(dirname "$0")/../java-kafka-consumer-many-steps/files/." .
git init -q .
git add -A
git -c user.name=eval -c user.email=eval@example.com -c commit.gpgsign=false commit -qm "Fulfillment service"
