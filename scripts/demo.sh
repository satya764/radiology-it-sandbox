#!/usr/bin/env bash
# The whole story from an empty sandbox: orders, images, broken studies, fixes, research export, audit.
# WARNING: wipes all sandbox data (docker compose down -v), including the engine admin password.
set -euo pipefail
cd "$(dirname "$0")/.."

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
wait_for() {  # wait_for NAME CMD...
  local name=$1; shift
  for _ in $(seq 1 90); do "$@" >/dev/null 2>&1 && return 0; sleep 2; done
  echo "$name did not come up"; exit 1
}
json() { python3 -c "import json,sys; rows=json.load(sys.stdin); [print('  ' + '  '.join(str(r.get(k) or '-') for k in sys.argv[1:])) for r in rows]" "$@"; }

if [[ "${1:-}" != "--yes" ]]; then
  read -r -p "This deletes all sandbox data. Continue? [y/N] " answer
  [[ "$answer" == [yY] ]] || exit 0
fi

say "Starting a clean sandbox"
docker compose down -v --remove-orphans >/dev/null 2>&1
docker compose up -d --build >/dev/null 2>&1 || { docker compose up -d --build; exit 1; }  # show errors only
wait_for "PACS" curl -sf http://localhost:8042/system
wait_for "orders API" curl -sf http://localhost:8000/health
wait_for "interface engine" curl -skf -u admin:admin -H "X-Requested-With: OpenAPI" https://127.0.0.1:8443/api/server/version
scripts/load_channel.sh

say "EHR sends 5 orders over HL7, then cancels one"
order() { python3 scripts/send_order.py "$@" | grep -E '^MSA'; }
order --accession ACC-1001 --patient-id SYN-0001 --name DOE^JANE --birth 19800101 --procedure "CT CHEST"
order --accession ACC-1002 --patient-id SYN-0002 --name ROE^RICHARD --birth 19750615 --procedure "CT ABDOMEN PELVIS"
order --accession ACC-1003 --patient-id SYN-0003 --name POE^PAT --birth 19920930 --procedure "CT HEAD"
order --accession ACC-1007 --patient-id SYN-0006 --name LOE^LEE --birth 19900303 --procedure "CT HEAD"
order --accession ACC-1004
order --accession ACC-1004 --cancel
curl -s http://localhost:8000/orders | json accession patient_id procedure_text status

say "Scanners send 4 good studies and 4 with mistakes"
uv run -q scripts/seed_studies.py
uv run -q scripts/seed_studies.py --broken
sleep 12  # the PACS marks a study complete after 10 s with no new images

say "Broken-study check"
curl -s -X POST http://localhost:8000/checks/run; echo
curl -s http://localhost:8000/issues | json id accession issue detail

say "Imaging tech fixes one"
first=$(curl -s http://localhost:8000/issues | python3 -c "import json,sys; print(json.load(sys.stdin)[0]['id'])")
curl -s -X POST "http://localhost:8000/issues/$first/resolve" -H 'Content-Type: application/json' \
  -d '{"by": "imaging-tech-1", "note": "Reviewed with ordering physician"}'; echo

say "Research export of ACC-1001, checked for leaks"
uv run -q scripts/deidentify.py ACC-1001

say "Audit trail for ACC-1001"
curl -s "http://localhost:8000/audit?subject=ACC-1001" | json at actor action

say "Trying to erase the audit trail"
docker compose exec -T db psql -U radiology -c "DELETE FROM audit_log;" 2>&1 | grep ERROR || true

say "Done. Viewer: http://localhost:8042/ohif/   Orders API: http://localhost:8000/docs"
