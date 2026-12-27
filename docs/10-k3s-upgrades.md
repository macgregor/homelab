---
name: k3s-upgrades
description: >
  Load this document when planning or executing a k3s/Kubernetes upgrade: current versions, constraints,
  known risks and open questions. Routine image/chart bumps are in 08-maintenance.md.
categories: [kubernetes, operations]
tags: [k3s, upgrades, backlog, datastore, mariadb]
related_docs:
  - docs/08-maintenance.md
  - docs/02-rpis-and-k3s.md
  - docs/03-persistence.md
  - docs/04-networking.md
complexity: advanced
---

# k3s / Kubernetes upgrade

Status: **not started**. This is a pickup list of current facts, risks and open questions, not a procedure; the step-by-step method for a bump is in [Maintenance](08-maintenance.md#k3s-upgrades). Facts below were verified 2026-12-27; re-verify before relying on them. For routine image/chart bumps see [Maintenance](08-maintenance.md#routine-image-version-bumps); this is not a tag bump.

## Current state

- Both nodes run **k3s v1.33.1+k3s1** (pinned as `k3s_version` in `ansible/inventory/group_vars/all.yaml`), containerd 2.0.5-k3s1, vendor Pi kernel 6.1.31 (excluded from dnf, see [RPis and k3s](02-rpis-and-k3s.md)), **cgroup v2**. The newest k3s releases are v1.37.x; 1.33.1 is far behind its own minor's latest patch and likely out of upstream support.
- Kubernetes minors must be stepped **one at a time** (1.33 -> 1.34 -> 1.35 -> 1.36 -> 1.37); nothing in the cluster caps the version any more (our ingress is Traefik on Gateway API, which supports current Kubernetes).
- Topology: one control-plane node (k3-m1, 4GB) and one worker (k3-n1, 8GB), Rocky Linux 9 aarch64. The control plane is not HA, so upgrading it means API downtime (running pods and Traefik keep serving meanwhile).
- The datastore is **MariaDB 10.11 on the Synology** (kine over MySQL), not embedded etcd, to reduce SD-card wear. Only four InnoDB flush/I/O options are customised ([Persistence](03-persistence.md#innodb-tuning)).
- k3s-managed components that move with it: CoreDNS, metrics-server, local-path-provisioner. The packaged Traefik and ServiceLB are disabled; MetalLB, Traefik (two Helm releases), the Gateway API CRDs and cert-manager are ours, so their versions are independent of k3s.
- Flags that must keep working across hops: `--disable traefik`, `--disable servicelb`, `--disable-cloud-controller`, `--flannel-backend=host-gw`, `--node-taint CriticalAddonsOnly=true:NoSchedule`, `--datastore-endpoint`, and the controller-manager/scheduler leader-election and node-monitor arguments (`ansible/roles/k3s/*/templates/k3s.service`).

## Risks

- **Datastore large-object limit.** Updating or deleting an object of roughly 600KB or more through the MariaDB-backed datastore times out (create works); see [Maintenance](08-maintenance.md) for the measurements and the hand-pruning procedure. A k3s upgrade rewrites many objects (CRDs, ConfigMaps, bundled add-on HelmChart objects); anything near the limit can stall it and leave the cluster half-migrated. The cert-manager Helm release Secrets (about 640KB) are over the limit today, so do not upgrade cert-manager during the window. The root cause is not yet identified (live MariaDB settings such as `max_allowed_packet` and the InnoDB log size still need checking).
- **Rollback is the database backup.** k3s binary downgrades are not supported across minors, so a verified `mysqldump` of the `kubernetes` database (taken after any pruning) is mandatory before every minor hop. Patch-level rollback within a minor is fine.
- **Gateway API CRD ownership.** Newer k3s releases bundle Gateway API CRDs with their packaged Traefik. Confirm that `--disable traefik` also skips them; our CRDs come from `just gateway-api-deploy`.
- **Unattended reboots.** The router PoE watchdog can power-cycle the Pis in a loop if they stop answering pings; make sure it is deliberately configured before starting.
- **Single worker.** Draining k3-n1 evicts everything (nothing can reschedule to the tainted control plane), so upgrade the worker without a drain; the agent restart only interrupts pods if containerd restarts.

## Open questions

- Per-minor API removals and deprecations versus our manifests and Helm charts (`kubectl get --raw /metrics | grep apiserver_requested_deprecated_apis`, chart compatibility matrices).
- Kine/MariaDB 10.11 compatibility with the target k3s releases (check each release note).
- containerd 2.x with the vendor kernel 6.1.31 in newer k3s releases.
- Whether the `k3s.service` flags above have been renamed or removed between 1.33 and the target.
- Whether to move the server token into `--token-file`.
- Whether to use the upgrade to change the datastore or add HA (currently out of scope).
