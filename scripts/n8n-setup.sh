#!/usr/bin/env bash
# Loads lead-radar's credentials and workflows into n8n and publishes them. n8n applies a
# workflow published from the command line when it starts, so this stops n8n, imports with
# one-off containers on its volume, and starts it again. Safe to run again: it replaces the
# three workflows and their credentials.
#
# Arguments go to `lead-radar n8n-files`, to change a Config node field while loading:
#   scripts/n8n-setup.sh --set area_relation_id=2032280 --set area_label=Львів
set -euo pipefail
cd "$(dirname "$0")/.."

workdir="$(mktemp -d)"
trap 'rm -rf "$workdir"' EXIT

uv run --locked lead-radar n8n-files --output "$workdir/import" "$@"

n8n_cli() {
  # A one-off container with n8n's settings and volume; the image runs `n8n <arguments>`.
  docker compose run --rm -T --no-deps n8n "$@"
}

docker compose stop n8n
# The files hold secrets, so they reach n8n through stdin and are never written into a container.
n8n_cli import:credentials --input=/dev/stdin < "$workdir/import/credentials.json"
for workflow in "$workdir"/import/workflows/*.json; do
  # Without --separate, n8n expects an array of workflows.
  { printf '['; cat "$workflow"; printf ']'; } | n8n_cli import:workflow --input=/dev/stdin
done
# The notify and error workflows must be published too: n8n calls only published workflows.
for id in LeadRadarNotify1 LeadRadarError01 LeadRadarMain001; do
  n8n_cli publish:workflow --id="$id"
done
docker compose up -d --wait n8n
echo "Done. Open http://$(docker compose port n8n 5678) and run 'Lead radar' with its Run now node."
