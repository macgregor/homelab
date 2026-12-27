#!/usr/bin/env python3
"""Compare container images running in the cluster with the latest upstream releases.

Read-only. Stdlib only. Uses kubectl (KUBECONFIG from .envrc) and the GitHub releases
API (set GITHUB_TOKEN to avoid the 60 requests/hour unauthenticated limit).

Usage:
    scripts/homelab-image-audit.py            # table of running vs latest
    scripts/homelab-image-audit.py --json     # machine-readable
    scripts/homelab-image-audit.py --unpinned # only list :latest / untagged images

Add new apps to COMPONENTS below. "match" is a substring of the image repository.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

# name -> (image repository substring, GitHub owner/repo, tag prefix to strip, risk note)
COMPONENTS = [
    ("jellyfin", "jellyfin", "jellyfin/jellyfin", "v", "MAJOR: one-way DB migration, back up first"),
    ("radarr", "radarr", "Radarr/Radarr", "v", "MAJOR: .NET/DB migration, back up first"),
    ("sonarr", "sonarr", "Sonarr/Sonarr", "v", ""),
    ("prowlarr", "prowlarr", "Prowlarr/Prowlarr", "v", "MAJOR: back up first"),
    ("qbittorrent", "qbittorrent", "qbittorrent/qBittorrent", "release-", ""),
    ("gluetun", "qdm12/gluetun", "qdm12/gluetun", "v", ""),
    ("seerr", "seerr", "seerr-team/seerr", "v", ""),
    ("decluttarr", "decluttarr", "ManiMatter/decluttarr", "v", ""),
    ("mealie", "mealie", "mealie-recipes/mealie", "v", "MAJOR: stepwise, Postgres + data backup"),
    ("grafana", "grafana/grafana", "grafana/grafana", "v", "MAJOR: unified-storage migration, back up first"),
    ("victoria-metrics", "victoria-metrics", "VictoriaMetrics/VictoriaMetrics", "v", "no downgrade after v1.158"),
    ("victoria-logs", "victoria-logs", "VictoriaMetrics/VictoriaLogs", "v", ""),
    ("telegraf", "telegraf", "influxdata/telegraf", "v", ""),
    ("vector", "vector", "vectordotdev/vector", "v", ""),
    ("kube-state-metrics", "kube-state-metrics", "kubernetes/kube-state-metrics", "v", ""),
    ("cert-manager", "cert-manager-controller", "cert-manager/cert-manager", "v", "one minor at a time"),
    ("traefik", "traefik", "traefik/traefik", "v", "Helm chart pinned in kube/sys/traefik/*/helmfile.yaml and trim-chart.sh args"),
    ("metallb", "metallb/controller", "metallb/metallb", "v", ""),
    ("democratic-csi", "democratic-csi/democratic-csi", "democratic-csi/democratic-csi", "v", ""),
    ("syncthing", "syncthing/syncthing", "syncthing/syncthing", "v", "DB migration, back up first"),
    ("syncthing-relay", "relaysrv", "syncthing/syncthing", "v", ""),
]


def running_images():
    out = subprocess.run(
        ["kubectl", "get", "pods", "-A", "-o", "json"], capture_output=True, text=True, timeout=60
    )
    if out.returncode != 0:
        sys.exit(f"kubectl failed: {out.stderr.strip()}")
    images = set()
    for pod in json.loads(out.stdout)["items"]:
        for c in pod["spec"].get("containers", []) + pod["spec"].get("initContainers", []):
            images.add(c["image"])
    return sorted(images)


def split_image(image):
    image = image.split("@", 1)[0]
    repo, _, tag = image.rpartition(":")
    if not repo or "/" in tag:
        return image, "latest"
    return repo, tag


_CACHE = {}


def github_token():
    """GITHUB_TOKEN, else `gh auth token` if the GitHub CLI is logged in, else None."""
    if os.environ.get("GITHUB_TOKEN"):
        return os.environ["GITHUB_TOKEN"]
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def latest_tag(repo, prefix):
    """Highest stable version tag, for repos without GitHub releases."""
    url = f"https://api.github.com/repos/{repo}/tags?per_page=100"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    token = github_token()
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            names = [t["name"] for t in json.load(resp)]
    except Exception as e:  # noqa: BLE001
        print(f"warning: {repo} tags: {e}", file=sys.stderr)
        return None
    names = [n for n in names if re.fullmatch(re.escape(prefix) + r"\d+(\.\d+)*", n)]
    return max(names, key=lambda n: numeric(n[len(prefix):]), default=None)


def latest_release(repo, prefix):
    """Latest GitHub release tag for repo (cached). Returns '?' on rate limit or error."""
    if repo not in _CACHE:
        url = f"https://api.github.com/repos/{repo}/releases/latest"
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
        token = github_token()
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                _CACHE[repo] = json.load(resp)["tag_name"]
        except urllib.error.HTTPError as e:
            if e.code == 404:  # repo publishes tags but no GitHub releases
                _CACHE[repo] = latest_tag(repo, prefix)
            else:
                print(f"warning: {repo}: {e} (GitHub rate limit? set GITHUB_TOKEN)", file=sys.stderr)
                _CACHE[repo] = None
        except Exception as e:  # noqa: BLE001 - network error; report as unknown
            print(f"warning: {repo}: {e}", file=sys.stderr)
            _CACHE[repo] = None
    tag = _CACHE[repo]
    if tag is None:
        return "?"
    return tag[len(prefix):] if prefix and tag.startswith(prefix) else tag


def numeric(v):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


def same_version(a, b):
    """Equal on the components both versions have (7.0.3 == 7.0.3.10918, 1.41-alpine == 1.41.0)."""
    n = min(len(a), len(b), 3)
    return a[:n] == b[:n]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--unpinned", action="store_true", help="only list :latest/untagged images")
    args = ap.parse_args()

    images = running_images()
    rows, unpinned = [], []
    for image in images:
        repo, tag = split_image(image)
        if tag in ("latest", "alpine") or re.fullmatch(r"[a-z-]+", tag):
            unpinned.append(image)
    if args.unpinned:
        print("\n".join(unpinned) or "none")
        return

    seen = set()
    for name, match, gh, prefix, note in COMPONENTS:
        for image in images:
            repo, tag = split_image(image)
            if match in repo and (name, image) not in seen:
                seen.add((name, image))
                latest = latest_release(gh, prefix)
                cur = tag.removeprefix("v")
                if latest == "?":
                    status = "unknown"
                elif tag == "latest":
                    status = "UNPINNED"
                elif same_version(numeric(cur), numeric(latest.removeprefix("v"))):
                    status = "current"
                elif numeric(cur)[:1] != numeric(latest.removeprefix("v"))[:1]:
                    status = "MAJOR behind"
                else:
                    status = "behind"
                rows.append(
                    {"component": name, "running": tag, "latest": latest, "status": status, "note": note, "image": image}
                )

    if args.json:
        print(json.dumps(rows, indent=2))
        return
    w = max(len(r["component"]) for r in rows)
    print(f"{'COMPONENT':<{w}}  {'RUNNING':<26} {'LATEST':<16} {'STATUS':<13} NOTE")
    for r in rows:
        print(f"{r['component']:<{w}}  {r['running'][:25]:<26} {r['latest']:<16} {r['status']:<13} {r['note']}")
    print(f"\nUnpinned images ({len(unpinned)}): " + ", ".join(unpinned))


if __name__ == "__main__":
    main()
