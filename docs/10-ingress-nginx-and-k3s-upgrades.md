---
name: ingress-nginx-and-k3s-upgrades
description: >
  Load this document when planning the replacement of ingress-nginx (archived upstream) or
  upgrading k3s/Kubernetes. A backlog of known facts, unknowns and decisions; no solutions chosen yet.
categories: [kubernetes, networking, operations]
tags: [ingress-nginx, gateway-api, k3s, upgrades, backlog, security]
related_docs:
  - docs/04-networking.md
  - docs/08-maintenance.md
  - docs/02-rpis-and-k3s.md
complexity: advanced
---

# ingress-nginx replacement and k3s upgrade (backlog)

Status: **not started**. This is a pickup list: what we know, what we don't, and what needs deciding. It deliberately proposes no solution. Facts below were gathered 2026-12-18; re-verify before relying on them.

For routine image/chart bumps see [Maintenance](08-maintenance.md#routine-image-version-bumps). Neither item here is a tag bump.

## 1. ingress-nginx is archived

### Known

- The Kubernetes project retired ingress-nginx (announced 2025-11-11) and archived the repo on **2026-03-24**. No further releases, bug fixes or security fixes.
- Last release: controller **v1.15.1** / Helm chart **4.15.1** (supports Kubernetes 1.31-1.35). That is exactly what we run.
- Existing deployments keep working; charts and images remain available. Upstream recommends moving to the Gateway API.
- Two controllers, both Helm via `kube/sys/ingress-nginx/{external,internal}/` and fronted by MetalLB VIPs:
  - `nginx-external` (192.168.1.220): ModSecurity + OWASP CRS enabled, proxy protocol (Cloudflare), SSL passthrough enabled. Reached from the internet via the router DNAT/firewall rules for Cloudflare IPs.
  - `nginx-internal` (192.168.1.221): LAN/VPN only, SSL passthrough enabled.
- 14 Ingress objects: 3 on `nginx-external` (jellyfin, seerr, synology-dsm), 11 on `nginx-internal`. All use the default cert-manager ClusterIssuer (Let's Encrypt, Cloudflare DNS-01).
- Annotations in use: `backend-protocol`, `enable-modsecurity`, `proxy-body-size`, `proxy-buffering`, `proxy-read-timeout`, `proxy-send-timeout`, `proxy-ssl-secret/verify/ciphers/protocols` (the ChaCha20 backend-TLS workaround in [Networking](04-networking.md#backend-tls-cipher-selection-arm--chacha20)).
- Things outside the cluster that depend on the two VIPs: router static DNS CNAMEs (`ingress-external.homelab`, `ingress-internal.homelab`), the Cloudflare DNAT and forward rules, and `scripts/homelab-sync-dns.sh` (scans Ingress resources and their class to regenerate router DNS).
- No Gateway API CRDs are installed today.
- Client-facing cipher list and ChaCha20 preference are set in the controllers' `ssl-ciphers` config (Pi 4 has no AES acceleration).

### Unknown / needs investigation

- Which replacement is viable on ARM64 Raspberry Pi 4 (4GB control plane, 8GB worker): a Gateway API implementation, or another maintained ingress controller. Image availability for arm64, memory/CPU footprint, maturity.
- WAF: what replaces ModSecurity + OWASP CRS on the external path, and whether it is needed given Cloudflare already proxies.
- Preserving the real client IP from Cloudflare (proxy protocol vs forwarded headers) and trusted-proxy config.
- Whether SSL passthrough is actually used by any Ingress (config enables it; no `ssl-passthrough` annotation seen in current Ingresses).
- Equivalent of per-Ingress backend TLS settings (cipher/protocol pinning, client cert secret) and of the proxy timeout/body-size/buffering annotations.
- How cert-manager issues certificates for the new resource types (Ingress shim vs Gateway integration).
- Impact on `homelab-sync-dns.sh` and the CNAME-based split DNS design, and on the MetalLB VIP assignments (220/221).
- Whether Synology DSM (`synology-dsm`, external) has special backend-TLS needs.
- Behaviour of long-lived/streaming apps (Jellyfin, Syncthing GUI, qBittorrent) through any new data path.

### Decisions needed

- Target technology and whether to migrate in place or run old and new side by side.
- Cutover order (internal first is the obvious low-risk start) and rollback.
- Interim posture while ingress-nginx stays unpatched: what exposure is acceptable on the external controller.
- Timing relative to the k3s upgrade (ingress-nginx supports Kubernetes only up to 1.35).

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

- Target version and whether to do it before or after the ingress replacement.
- Whether to take this opportunity to change the datastore or add HA (currently out of scope).

## How to start

1. Read [Networking](04-networking.md) and [Maintenance](08-maintenance.md) (patching and upgrade sections).
2. Pick one section above, resolve its "Unknown" list into written findings, then make the decisions.
3. Write the plan in `docs/plans/` (gitignored), then execute with backups verified first.
