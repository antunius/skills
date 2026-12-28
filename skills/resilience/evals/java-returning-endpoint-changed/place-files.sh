#!/usr/bin/env bash
# The project of java-returning-no-change plus a later commit: a new write in the order endpoint, a new refund endpoint and
# the shipment listener removed.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
bash "$here/../java-returning-no-change/place-files.sh"
src=src/main/java/com/example/store
rm "$src/ShipmentListener.java"
cp "$here"/files/*.java "$src/"
python3 - "$src/OrderService.java" <<'PY'
import sys
path = sys.argv[1]
text = open(path, encoding="utf-8").read()
old = "Order order = orders.save(Order.from(cmd));"
assert old in text
open(path, "w", encoding="utf-8").write(text.replace(old, old + "\n        customers.save(Customer.lastOrder(cmd));"))
PY
git add -A
git -c user.name=eval -c user.email=eval@example.com -c commit.gpgsign=false commit -qm "Refunds, last order of the customer, shipments moved to another service"
