---
name: ingress-nginx-and-k3s-upgrades
description: >
  Load this document for the record of the ingress-nginx -> Traefik/Gateway API migration (completed
  2026-12-27) or when planning a k3s/Kubernetes upgrade (open backlog of known facts and decisions).
categories: [kubernetes, networking, operations]
tags: [ingress-nginx, traefik, gateway-api, k3s, upgrades, backlog, security]
related_docs:
  - docs/04-networking.md
  - docs/08-maintenance.md
  - docs/02-rpis-and-k3s.md
complexity: advanced
---

# ingress-nginx replacement (done) and k3s upgrade (backlog)

Status: **section 1 is done** (ingress-nginx replaced by Traefik on the Gateway API, 2026-12-27); **section 2 (k3s upgrade) is not started** and is now unblocked. Section 2's facts were gathered 2026-12-18; re-verify before relying on them.

For routine image/chart bumps see [Maintenance](08-maintenance.md#routine-image-version-bumps). Neither item here is a tag bump.

## 1. ingress-nginx replacement: DONE (2026-12-27)

ingress-nginx was archived upstream on 2026-03-24 (last release controller v1.15.1 / chart 4.15.1, Kubernetes 1.31-1.35 only), which would have blocked the k3s upgrade past 1.35. It was replaced in one day, in three phases, with the 14 hosts verified identical (status code and byte count) at every step and the old controller kept parked as an instant rollback until the end.

**Final state** (details and operating notes in [Networking](04-networking.md#ingress-gateway-api-on-traefik)):
- Two self-managed Traefik releases (`kube/sys/traefik/{external,internal}/`), Gateway API controllers on the same MetalLB VIPs (.220 / .221), so no router, firewall or DNS change was needed.
- One Gateway per class with a listener (and cert-manager gateway-shim certificate) per host; 14 HTTPRoutes in the apps' `network.yml`; no Ingress objects remain.
- DSM backend TLS via `BackendTLSPolicy` (validated, TLS 1.2 + ChaCha20). Explicit body-size Middleware on every route except DSM.
- No WAF (decision record in Networking): the ModSecurity install was detection-only and had logged 20 probe events in 14 days. The Traefik access log goes to VictoriaLogs.

**What was done, in order:** Phase 0 spike on test VIPs (Traefik with the ingress-nginx provider, WAF options measured); Phase 1 engine swap behind the existing Ingress objects (VIP handover in ~1 s, ingress-nginx parked on spare IPs); Phase 2 Gateway API (CRDs v1.7.0, cert-manager `enableGatewayAPI`, Gateways, HTTPRoutes, `homelab-sync-dns.sh` reads HTTPRoute `parentRefs`); Phase 3 decommission (`helmfile destroy` both releases, namespace removed, nginx-format Vector parsing, dashboard panels and `obs-query` commands moved to the Traefik log format).

**Findings worth keeping:**
- **Datastore large-object limit**: updating or deleting Secrets over ~500-600 KB hangs (see [Maintenance](08-maintenance.md)). It forced `historyMax: 2`, the trimmed Traefik chart (`trim-chart.sh`) and a hand-pruning step before the cert-manager sync. The root cause (probably MariaDB settings, see [Persistence](03-persistence.md)) is still uninvestigated and matters for the k3s upgrade.
- **DSM's own certificate had been expired since 2026-01-10** without anyone noticing, because nginx skipped backend verification. The acme.sh deploy step was the weak link; the renewal script is now version-controlled and logs (`kube/app/synology-dsm/cert-renew.sh`).
- The Traefik ingress-nginx provider ignores TLS options and cannot attach per-Ingress middleware, which is why Gateway API (not the provider) is the final design.

## 2. k3s / Kubernetes upgrade

### Known

- Both nodes run **k3s v1.33.1+k3s1** (pinned as `k3s_version` in `ansible/inventory/group_vars/all.yaml`). Latest release seen: **v1.37.4+k3s1** (2026-12-16). 1.33.1 is well behind and likely out of upstream support.
- Upgrade mechanism today: bump `k3s_version`, run `ansible-playbook k3-install.yml` ([Maintenance](08-maintenance.md#k3s-upgrades)).
- Kubernetes minors must be stepped one at a time (1.33 -> 1.34 -> 1.35 -> 1.36 -> 1.37).
- Topology: one control-plane node (k3-m1, 4GB) and one worker (k3-n1, 8GB), Rocky Linux 9.9 aarch64, vendor Pi kernel 6.1.31 (not dnf-managed). Control plane is not HA, so upgrading it means API downtime.
- The datastore is **MariaDB on the Synology**, not embedded etcd (to reduce SD-card wear).
- k3s-managed components that move with it: CoreDNS (1.12.1), metrics-server (0.7.2), local-path-provisioner (0.0.31). Traefik and ServiceLB are disabled; MetalLB, ingress-nginx and cert-manager are ours.
- The cluster is currently idle, which lowers the cost of downtime.

### Unknown / needs investigation

- Which target minor is right (support window per minor, k3s channel recommendations) and how many hops are worth doing.
- Per-minor API removals and deprecations versus our manifests and Helm charts (`kubectl` deprecated-API check, chart compatibility matrices).
- MariaDB version and compatibility with the target k3s, and a verified backup/restore of the `kubernetes` database before touching the control plane.
- Whether the vendor Pi kernel (6.1.31), cgroup setup and containerd in newer k3s releases still work on these nodes.
- Rollback options: k3s binary downgrade is not generally supported across minors; the datastore backup is the real rollback.
- Changes needed in `ansible/roles/k3s/*` (service unit flags, removed/deprecated server flags, kubelet GC settings) between 1.33 and the target.
- Ordering and procedure for worker versus control plane, and drain/cordon behaviour with a single worker.
- SD-card wear and free space for new binaries and images during the upgrade.

### Decisions needed

- Target version (the ingress replacement is done, so the 1.35 ceiling no longer applies).
- Whether to take this opportunity to change the datastore or add HA (currently out of scope).

## How to start

1. Read [Networking](04-networking.md) and [Maintenance](08-maintenance.md) (patching and upgrade sections).
2. Resolve section 2's "Unknown" list into written findings, then make the decisions.
3. Write the plan in `docs/plans/` (gitignored), then execute with backups verified first.
