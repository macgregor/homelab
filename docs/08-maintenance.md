---
name: maintenance
description: >
  Load this document when upgrading Kubernetes components (Helm charts, container images),
  planning or executing upgrades, recovering from cluster failures, rotating certificates,
  or performing routine maintenance tasks.
categories: [kubernetes, operations]
tags: [upgrades, certificates, recovery, troubleshooting, maintenance, helm]
related_docs:
  - docs/02-rpis-and-k3s.md
  - docs/01-infrastructure-provisioning.md
  - docs/04-networking.md
complexity: intermediate
---

# Maintenance

## Upgrading Kubernetes Components

Components deploy via Helm (helmfile) or plain kubectl. The upgrade method depends on whether breaking changes involve immutable Kubernetes fields. Scale planning to the component's blast radius -- system infrastructure (`kube/sys/`) warrants thorough analysis and a written plan; application upgrades (media services, user apps) can skip to execution with lighter verification.

### Planning an Upgrade

Before writing any code, research the upgrade path: what changed, what breaks, and whether in-place upgrade works or uninstall+reinstall is required. For low-risk application upgrades, a quick changelog scan may suffice.

**1. Determine the version gap and read changelogs.**

Check the deployed version (`helm list -n <namespace>` for Helm, or the running image tag for kubectl-managed apps). Compare with the latest stable release. Read changelogs for every minor version in the gap -- breaking changes accumulate.

**2. Identify immutable field changes.**

Kubernetes prohibits modifying certain fields after creation (e.g., `matchLabels` on Deployments, `spec.attachRequired` on CSIDriver objects). If any chart version in the upgrade path changed an immutable field's default, in-place `helmfile apply` fails. This determines the upgrade method:

- **No immutable changes**: In-place upgrade via `helmfile apply` or `kubectl apply`. Simpler, lower risk, supports `helm rollback`.
- **Immutable changes**: Must uninstall first, then reinstall. Order matters -- delete the old release, delete immutable objects (CSIDriver, etc.), apply file changes, then deploy. Expect brief service disruption.

**3. Check values schema changes.**

Helm charts rename, restructure, or change defaults for values between versions. Upstream charts publish a `values.yaml` with defaults -- diff the old and new versions to catch:
- Renamed keys (e.g., `external-snapshotter` to `externalSnapshotter`)
- Flipped defaults (e.g., `attachRequired: false` becoming `true`)
- Deprecated values (e.g., `installCRDs` replaced by `crds.enabled`)
- New features enabled by default that add unnecessary resource overhead (e.g., FRR sidecars, external attacher containers)

For kubectl-managed apps (e.g., CoreDNS), steps 2-3 are simpler: check for RBAC or config syntax changes, update the image tag, and `kubectl apply`.

**4. Assess data safety and blast radius.**

Understand what survives an uninstall. Key Kubernetes behaviors:
- Helm never deletes CRDs on uninstall (`helmfile destroy` preserves CRDs and their instances)
- PVs and PVCs are independent of the controllers that provisioned them
- Namespaces persist through uninstall/reinstall
- Services lose their LoadBalancer IPs during uninstall (MetalLB reassigns them on reinstall)

For components with multiple instances (e.g., internal + external ingress controllers), upgrade the lower-risk instance first, verify, then proceed.

**5. Document the plan.**

Write upgrade plans to `docs/plans/` (gitignored, ephemeral). Use a consistent structure:
- **Context**: Current version, target version, deployment method, current health
- **Breaking Changes**: Table with version, change, impact assessment, and mitigation
- **File Changes**: Exact edits needed, with before/after snippets
- **Upgrade Procedure**: Pre-flight checks, execution steps, post-upgrade verification, rollback steps
- **Observations**: Anything learned that might help future upgrades

### Upgrade Procedure Structure

Every upgrade follows the same phases:

**Pre-flight (read-only):** Verify the component is healthy before touching it. Record current state for rollback comparison -- pod status, image versions, helm chart versions, service IPs.

**Execute:** Apply file changes and deploy. For uninstall+reinstall upgrades, order matters: destroy old release, delete immutable objects, apply file edits, deploy new version. Never deploy with stale values files -- old values against a new chart silently produce wrong configuration.

**Post-upgrade verification:** Confirm pods are running, images are correct, and services have their IPs. Verify the component works, not just runs. Test end-to-end:
- DNS components: resolve internal and external names
- Ingress controllers: hit actual endpoints through the ingress
- Storage drivers: create and mount a test PVC
- Certificate managers: dry-run a Certificate creation through the webhook

**Rollback:** Document a rollback path before execution. For in-place Helm upgrades, `helm rollback <release> 0` reverts to the previous revision. For uninstall+reinstall upgrades: destroy the failed install, `git checkout` the file changes, redeploy with the old configuration.

### Recurring Patterns

Patterns from past upgrades:

**Pin chart versions in helmfile.yaml.** Without a version pin, `helmfile apply` silently pulls the latest chart version. Always pin: `version: x.y.z`. This makes upgrades intentional and rollbacks predictable.

**Clean up dead configuration during upgrades.** Upgrades are a natural time to remove stale values (unused annotations, references to undeployed components, deprecated value keys). Keep these cleanups in the same commit as the upgrade so the diff tells a coherent story.

**Separate risky follow-up work into its own commit.** When an upgrade enables a follow-up migration (e.g., migrating `spec.loadBalancerIP` to `metallb.io/loadBalancerIPs` annotations after a MetalLB chart swap), upgrade first, verify, then migrate in a separate commit. This keeps each change's blast radius small and rollback boundaries clean.

**Pre-pull images before uninstall+reinstall upgrades.** The downtime window shrinks when nodes already have the new images cached. During pre-flight, `ssh <node> "sudo crictl pull <image>:<tag>"` on each node. This avoids image pull delays when the new pods schedule after reinstall.

**Verify ARM64 image availability.** This cluster runs on Raspberry Pi (ARM64). Confirm the target version publishes `linux/arm64` images -- check the image registry or release notes. An image that supported ARM64 in the past may drop it in a future release.

**Chart swaps (e.g., Bitnami to upstream) always require uninstall+reinstall.** Different chart maintainers use different label selectors, values schemas, and resource naming. Treat a chart swap the same as an immutable field change.

## Routine Image Version Bumps

A few times a year, bump everything running on the cluster. Most bumps are a tag change; the work is in finding the ones that are not. Last full round: 2026-12-18 (all components current except Mealie, blocked on Postgres 10, and Vector, which the VictoriaLogs chart pins).

### 1. Inventory and lookup

```bash
just image-audit                     # running image vs latest upstream release, per component (kube/ justfile)
just image-audit --unpinned          # only floating tags (:latest etc.)
kubectl get pods -A -o jsonpath='{range .items[*]}{range .spec.containers[*]}{.image}{"\n"}{end}{end}' | sort -u
helm list -A                         # chart versions; app versions are in the APP VERSION column
```

`scripts/homelab-image-audit.py` asks the GitHub releases API (set `GITHUB_TOKEN`, otherwise the unauthenticated limit of 60 requests/hour runs out and rows show `?`). Where each version lives:

| Kind | Where |
|---|---|
| Plain manifests (media apps, mealie, syncthing-relay, cronjobs) | `image:` in `kube/<category>/<app>/<app>.yml` / `cronjob.yml` |
| Helm charts | `version:` in `kube/<category>/<app>/helmfile.yaml`; app image tag is chart-defined unless overridden in `helm-values.yml*` |
| democratic-csi driver | `driver.image.tag` in the values file (chart default is `latest`) |

**Pin everything.** A `:latest` tag hides the real version and the next pod restart changes it silently (democratic-csi was running v1.9.0 for 9 months on `:latest`). To pin an existing floating tag, first find what is running (`--version` in the container, logs, or `imageID` digest) and pin to that, so pinning is a no-op, then bump as a separate step. Exception: `badouralix/curl-jq` publishes only floating tags.

### 2. Classify migration risk before touching anything

Read the upstream release notes for every version between current and target, not just the last one. Look for: database/schema migration, "no downgrade", minimum dependency versions, removed Helm values, renamed ports/labels, changed API methods.

| Tier | Meaning | Procedure |
|---|---|---|
| 0 | Patch/minor, no migration | Bump, apply, check pod Ready and logs |
| 1 | Minor/major with a caveat (stepped path, one-way index, chart breaking changes) | Back up, `helm template` first, bump one step at a time |
| 2 | Major with a one-way data migration (the *arr apps, Jellyfin, Mealie) | **Cold** backup (scale to 0, then tar), one app at a time, verify before the next |
| 3 | Not a bump (Traefik/Gateway API, k3s) | Traefik chart: bump `trim-chart.sh` args and the helmfiles together; k3s: see [k3s Upgrades](10-k3s-upgrades.md) |

Order: system infrastructure, then observability, then media/apps. Do not batch Tier 1/2 items.

### 3. Backups

Config PVCs are `ReadWriteOnce`, so a cold backup uses a throwaway pod that mounts the PVC after the app is scaled down:

```bash
kubectl -n media scale deploy/<app> --replicas=0
kubectl -n media run <app>-backup --image=busybox:1.37.0 --restart=Never --overrides='{"spec":{"containers":[{"name":"b","image":"busybox:1.37.0","command":["sleep","900"],"volumeMounts":[{"name":"c","mountPath":"/config"}]}],"volumes":[{"name":"c","persistentVolumeClaim":{"claimName":"<app>-config"}}]}}'
kubectl -n media wait --for=condition=Ready pod/<app>-backup
kubectl -n media exec <app>-backup -- tar -C /config -czf - . > ~/homelab-backups/<date>/<app>.tgz
tar tzf ~/homelab-backups/<date>/<app>.tgz | grep -E '\.db$'      # verify the DBs are in it
kubectl -n media delete pod <app>-backup
```

Do not use `kubectl wait --for=delete -l app.kubernetes.io/name=<app>`: the label also matches finished CronJob pods and the wait times out. Hot `kubectl exec tar` of a running pod is fine as a second copy but SQLite files may be inconsistent.

| App | Back up | Notes |
|---|---|---|
| sonarr/radarr/prowlarr/qbittorrent/seerr | whole `/config` (SQLite) | radarr is about 770M mostly MediaCover |
| jellyfin | `/config` excluding `data/metadata` | metadata (about 9G) is regenerable cache; DBs are `data/jellyfin.db`, `data/library.db` |
| grafana | `/var/lib/grafana` | Grafana 13 migrates to unified storage, rollback = restore |
| victoriametrics | `POST /snapshot/create` (must be POST) | snapshot lives inside the data dir |
| syncthing | `/var/syncthing/config` only | folders are replicated elsewhere |
| mealie | `pg_dump` plus `/app/data` | see Mealie note below |

### 4. Applying

- **Plain manifests:** edit the tag, `kubectl apply -f`, `kubectl rollout status`, read logs for migration errors.
- **Helm charts:** the `just <app>-deploy` recipes run `helmfile apply`, which needs the `helm-diff` plugin (`helm plugin install https://github.com/databus23/helm-diff`; Helm 4 may require `--verify=false`). Without the plugin, run `helmfile sync` from the app directory (with `.envrc` loaded) instead. `helm rollback <release> <revision>` is the safety net. Run `helmfile template --skip-deps` first to catch values-schema rejections.
- Limit-sensitive pods: check `kubectl describe pod` for `OOMKilled` after a major bump (Grafana 13 needed more than 200Mi).

### 5. Verify

Pod Ready and no error logs is not enough. Per app: Sonarr/Radarr/Prowlarr: API `system/status` version, app links in Prowlarr, a download client present; qBittorrent: gluetun exit IP differs from the home IP; Seerr: `/api/v1/status` (slow first start on the Pis, about 60s); Grafana: health, datasource `health` endpoint, one live query, dashboards listed (and visually per CLAUDE.md); VictoriaMetrics: fresh samples and old data still queryable; cert-manager: `kubectl get certificate -A` all Ready, `kubectl apply --dry-run=server` of a Certificate; Jellyfin: `/System/Info/Public` version, library item counts and a scan in the UI.

### 6. Known gotchas

- **cert-manager:** upgrade one minor at a time (1.20 to 1.21 to 1.22). 1.21 renamed the metrics port to `http-metrics` and removed `prometheus.servicemonitor.targetPort/path`; 1.22 changes the default ECDSA curve to P-384 and tightens webhook validation. We use RSA and no ServiceMonitor, so nothing was needed.
- **VictoriaMetrics:** v1.158 writes a new index; downgrade makes data ingested by it unsearchable. Admin endpoints (snapshot, delete_series) reject GET.
- **Grafana 13:** chart 12+ ships Grafana 13, chart 13+ uses the distroless image (no `GF_*__FILE`, no `GF_INSTALL_PLUGINS`), chart 14+ validates values against a schema.
- **MetalLB:** the `frr-k8s-statuscleaner` rolling update can deadlock on a hostPort conflict (new pod Pending). Delete the old pod.
- **democratic-csi:** the node plugin restart briefly unregisters the driver; pods restarting at that moment report `FailedMount` until it re-registers.
- **linuxserver images:** never update inside the container; change the tag. Tags look like `12.4ubu2604-ls64` for Jellyfin, plain versions for the *arr apps. Check the tag exists on Docker Hub first.
- **Jellyfin major bumps:** plugins target one server ABI. Check each plugin's `targetAbi` in `/Packages` (Dashboard > Plugins > Catalog) and install the 12-compatible build via `POST /Packages/Installed/<name>?assemblyGuid=&version=` (needs a restart); keep the old version dirs in a sibling folder like `plugins-disabled-<old>`. 2026-12 round: Open Subtitles 25, Trakt 33, Session Cleaner 6 had 12 builds; JellyNext 1.3.0 (built for 10.11) still runs; Intro Skipper and LazyMan were empty stubs (no DLL) before the bump. Jellyfin 12 rejects the legacy `X-Emby-Token` header: use `Authorization: MediaBrowser Token="<key>"`. Seerr holds a Jellyfin API key in `/app/config/settings.json` if none is at hand. Do not interrupt the first-boot migration (several minutes on the Pi); it may delete library items whose files are missing (including plugin-generated virtual libraries). Check for case-only duplicate usernames beforehand (`Users` table).
- **Mealie:** the database is a shared **PostgreSQL 10.20** on the Synology (EOL). Mealie v2/v3 compatibility with Postgres 10 is unproven. Test against a throwaway copy of the database, or move to a modern Postgres, before bumping, and step v1 latest to v2 latest to v3 latest.
- **Datastore large-object limit (Helm release Secrets):** the k3s datastore (MariaDB via kine) can *create* objects of any size up to the API limit, but *updating or deleting* an object over roughly 500-600KB times out after ~34s (measured 2026-12-27: 500KB update/delete 0.5s, 600KB hangs). Helm stores the whole chart in each release Secret, so big charts can leave a release stuck in `pending-install`/`pending-upgrade` with an undeletable Secret. cert-manager's release Secrets are already 578-633KB. Mitigations: all helmfiles set `historyMax: 2`; the Traefik chart is trimmed of docs by `kube/sys/traefik/trim-chart.sh`. **Done for cert-manager on 2026-12-27 (revisions v5-v8 pruned by hand, then `helmfile sync` took 6s); repeat this procedure whenever a release has oversized old revisions: before the first cert-manager upgrade after `historyMax: 2`, prune its old revisions by hand** (Helm's own pruning would try to delete ~7 oversized Secrets and hang): for each old `sh.helm.release.v1.cert-manager.vN` Secret, `kubectl -n cert-manager patch secret <name> --type=merge -p '{"data":{"release":"eA=="}}'` (shrinks it), then `kubectl -n cert-manager delete secret <name>`; keep the newest two. Never delete the current revision this way. Root cause (probably MariaDB `max_allowed_packet`/InnoDB log settings in the tuned my.cnf, see [Persistence](03-persistence.md)) is not yet investigated.
- **GitHub rate limit:** see lookup above.

### 7. Record

Commit per component (`Bump <app> <old> -> <new>`) with a line on how it was verified, then update this section's "last full round" date. Leave any skipped item and the reason in the commit or here.

## k3s Upgrades

1. Pick a new version from https://github.com/k3s-io/k3s/releases (probably look for "Latest")
2. Update the k3s version in `ansible/inventory/group_vars/all.yaml`:
```
k3s_version: v1.xx.x+k3s1  # check https://github.com/k3s-io/k3s/releases for latest
```
3. Run `ansible-playbook k3-install.yml`.

### Agent Error Rejoining Cluster

https://github.com/k3s-io/k3s/issues/802#issuecomment-841748960

```
Jun 02 20:15:03 k3-n1 k3s[2335]: time="2024-06-02T20:15:03-04:00" level=info msg="Waiting to retrieve agent configuration; server is not ready: Node password rejected, duplicate hostname or contents of '/etc/rancher/node/password' may not match server passwd entry
```

Solution: from the master node (or any connected kubectl) run:
```
kubectl -n kube-system delete secrets <agent-node-name>.node-password.k3s
```

## Security Patching

What patches automatically, and how to verify it.

| Component | Mechanism | Schedule | Verify |
|-----------|-----------|----------|--------|
| RouterOS packages | `auto-update-packages.rsc` scheduler (`stable` channel, reboots on install) | daily 04:00 | `ssh router '/system package update check-for-updates once'` then `/system package update print` |
| RouterBOARD firmware | `auto-update-firmware.rsc` scheduler (+ `auto-upgrade=yes`) | daily 04:30 | `ssh router '/system routerboard print'` (current = upgrade) |
| Node OS packages | `dnf-automatic-install.timer` (`apply_updates=yes`, `ansible/roles/sys/templates/dnf-automatic.conf.j2`) | daily (~07:00, after `time-sync.target`) | `ssh k3-m1 'sudo dnf history \| head'`, `systemctl --failed` |
| Node reboots | `node-maintenance.timer` reboots only if glibc/systemd/openssl/linux-firmware changed since boot | 03:00 (k3-m1), 03:30 (k3-n1) | `sudo /usr/local/bin/node-maintenance.sh --check` |
| k3s | Manual (see k3s Upgrades above) | -- | `kubectl get nodes` |

The router's in-memory log is cleared on reboot, so prove past updates from VictoriaLogs (e.g. "Firmware upgraded successfully") rather than `run-count`, which also resets. VictoriaLogs retention is 7 days.

**Known gap: the node kernel is not patched by dnf.** Both Pis run the vendor Raspberry Pi kernel from the Rocky image (`6.1.31-v8.1.el9.altarch`, files in `/boot`, no kernel RPM installed). Rocky's stock `kernel` package (5.14) is in BaseOS but is not a drop-in for Pi 4 hardware. `dnf-automatic` therefore patches userland only, and the `needs-restarting -r` "reboot required" message is a false positive on these nodes (hence the custom check in `node-maintenance.sh`). Kernel/firmware updates require re-flashing a newer SIGAltArch Pi image or moving OS. The Pi kernel and firmware packages (`kernel-rpi*`, `raspberrypi2-*`) are deliberately excluded in `/etc/dnf/dnf.conf` (managed by the `sys` Ansible role). **Do not remove that exclusion.** On 2026-12-20 `dnf-automatic` pulled in `kernel-rpi-firmware` from the SIG AltArch RPi repo: it obsoletes `raspberrypi2-firmware`, installs to `/boot/efi/` (our FAT partition is mounted at `/boot`), and removed `start4.elf`/`fixup4.dat`/`bootcode.bin` from the FAT root. Nothing failed at upgrade time; both nodes then failed to boot ("firmware not found") at their next reboot. Recovery: mount the SD card elsewhere and copy `bootcode.bin fixup*.dat start*.elf` from `efi/` up to the FAT root.

### Boot-time dependencies (DNS and time)

The Pis have no RTC, so after a reboot the clock is wrong until chrony syncs. If the router's DNS is down at that moment (e.g. DoH certificate failure, see [Networking](04-networking.md#dns-over-https-trust-sslcom-roots)), chrony cannot resolve `2.rocky.pool.ntp.org`, ends up with no sources and the clock can stay weeks stale, which breaks dnf (`certificate is not yet valid`) and TLS. The `sys` role adds IP-literal NTP servers to `/etc/chrony.conf` (tag `chrony`) so time sync does not depend on DNS. Recovery on a node with a stale clock: `sudo systemctl restart chronyd && sudo chronyc makestep`, then `sudo systemctl start dnf-automatic-install.service`.

### Router syslog rules

`mikrotik-configure.yml --tags syslog` keeps exactly one `victorialogs` rule per topic (firewall, system, critical, error, warning) and removes duplicates. Expect `:put [:len [/system logging find where action=victorialogs]]` to print 5.

### VictoriaMetrics crash loop after an unclean shutdown

Symptom: `victoriametrics-server-0` in CrashLoopBackOff with `FATAL: cannot parse ".../metadata.json": unexpected end of JSON input` (or `part ... is listed in parts.json`). Cause: an interrupted merge left a part directory with empty files. Fix: mount the PV's NFS share on a node (path from `kubectl get pv <pv> -o jsonpath='{.spec.csi.volumeAttributes}'`), move the empty part directory to a quarantine folder outside `data/`, remove its ID from the matching `parts.json` (a JSON object with `Small`/`Big` lists; back it up first), unmount, delete the pod.

## Server OS Upgrade

Not recommended -- in-place OS upgrades caused enough issues that a fresh install is faster and more reliable. Flash a fresh SD card and re-run the provisioning playbooks instead.

## Rotating k3s Certs

https://docs.k3s.io/cli/certificate#rotating-self-signed-ca-certificates

```
wget https://raw.githubusercontent.com/k3s-io/k3s/master/contrib/util/rotate-default-ca-certs.sh
sudo bash rotate-default-ca-certs.sh
sudo k3s certificate rotate-ca --path=/var/lib/rancher/k3s/server/rotate-ca
sudo systemctl restart k3s
```

### Cert Weirdness Recreating Master Node

```
Dec 28 11:43:36 k3-m1 k3s[9577]: time="2023-12-28T11:43:36-05:00" level=fatal msg="/var/lib/rancher/k3s/server/tls/etcd/peer-ca.crt, /var/lib/rancher/k3s/server/tls/etcd/server-ca.crt, /var/lib/rancher/k3s/server/cred/ipsec.psk, /var/lib/rancher/k3s/server/tls/request-header-ca.crt, /var/lib/rancher/k3s/server/tls/server-ca.crt, /var/lib/rancher/k3s/server/tls/client-ca.crt, /var/lib/rancher/k3s/server/tls/client-ca.key, /var/lib/rancher/k3s/server/tls/etcd/peer-ca.key, /var/lib/rancher/k3s/server/tls/etcd/server-ca.key, /var/lib/rancher/k3s/server/tls/request-header-ca.key, /var/lib/rancher/k3s/server/tls/server-ca.key, /var/lib/rancher/k3s/server/tls/service.key newer than datastore and could cause a cluster outage. Remove the file(s) from disk and restart to be recreated from datastore."
```

```
sudo rm /var/lib/rancher/k3s/server/tls/etcd/peer-ca.crt /var/lib/rancher/k3s/server/tls/etcd/server-ca.crt /var/lib/rancher/k3s/server/cred/ipsec.psk /var/lib/rancher/k3s/server/tls/request-header-ca.crt /var/lib/rancher/k3s/server/tls/server-ca.crt /var/lib/rancher/k3s/server/tls/client-ca.crt /var/lib/rancher/k3s/server/tls/client-ca.key /var/lib/rancher/k3s/server/tls/etcd/peer-ca.key /var/lib/rancher/k3s/server/tls/etcd/server-ca.key /var/lib/rancher/k3s/server/tls/request-header-ca.key /var/lib/rancher/k3s/server/tls/server-ca.key /var/lib/rancher/k3s/server/tls/service.key
sudo systemctl restart k3s
```
