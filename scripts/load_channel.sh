#!/usr/bin/env bash
# Load and deploy the HL7 channel through the engine's REST API, no admin client needed.
# A fresh engine uses admin/admin. If you changed the password: ENGINE_PASSWORD=... scripts/load_channel.sh
set -euo pipefail
cd "$(dirname "$0")/.."

API=https://127.0.0.1:8443/api
AUTH="${ENGINE_USER:-admin}:${ENGINE_PASSWORD:-admin}"
CHANNEL=engine/channels/radiology-orders.xml
ID=$(sed -n 's:^  <id>\(.*\)</id>$:\1:p' "$CHANNEL" | head -1)

api() { curl -sk -f -u "$AUTH" -H "X-Requested-With: OpenAPI" "$@"; }

# create it, or overwrite it if it already exists
api -X POST "$API/channels" -H "Content-Type: application/xml" --data-binary @"$CHANNEL" >/dev/null \
  || api -X PUT "$API/channels/$ID?override=true" -H "Content-Type: application/xml" --data-binary @"$CHANNEL" >/dev/null
api -X POST "$API/channels/$ID/_deploy" >/dev/null
echo "Channel $ID deployed."
