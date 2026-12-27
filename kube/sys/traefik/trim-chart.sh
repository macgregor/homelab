#!/usr/bin/env bash
# Fetch the Traefik chart and strip bundled docs before installing.
#
# Why: Helm stores the whole chart (including Changelog.md, VALUES.md, EXAMPLES.md ...) inside the release
# Secret. For traefik/traefik that makes the Secret ~870KB. The k3s datastore (MariaDB via kine) can create
# objects that large but UPDATING OR DELETING them times out (observed 2026-12-27: 800KB delete hangs at 34s,
# 400KB is instant), which leaves the Helm release stuck in "pending-install" and the Secret undeletable.
# Trimmed, the release Secret is small. See docs/plans/ingress-migration.md.
set -euo pipefail
VERSION="${1:?usage: trim-chart.sh <chart-version>}"
DEST="$(cd "$(dirname "$0")" && pwd)/.chart"
if [[ -f "$DEST/traefik/Chart.yaml" ]] && grep -q "^version: ${VERSION}$" "$DEST/traefik/Chart.yaml"; then
  exit 0
fi
rm -rf "$DEST"
mkdir -p "$DEST"
helm repo add traefik https://traefik.github.io/charts >/dev/null 2>&1 || true
helm pull traefik/traefik --version "$VERSION" --untar --untardir "$DEST" >/dev/null
rm -f "$DEST"/traefik/{Changelog.md,VALUES.md,EXAMPLES.md,README.md,Guidelines.md,LICENSE}
