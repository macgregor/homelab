---
name: security
description: >
  Load this document when implementing authentication, access control, authorization
  proxies, or security policy for the homelab.
categories: [kubernetes, security]
tags: [authentication, authorization, oauth-proxy, sso, access-control]
related_docs:
  - docs/04-networking.md
  - docs/01-infrastructure-provisioning.md
complexity: intermediate
---

# Security

This document covers authentication, access control, and security hardening across the homelab infrastructure.

## Threat Model

Security decisions are informed by the threat model:

- **Environment**: Small home lab serving a few specific people, not a shared platform
- **Data sensitivity**: Low. Non-personal media files, isolated service credentials
- **Primary concern**: Publicly accessible services (Jellyfin, Seerr exposed via DNS/Cloudflare)
- **Attack type**: Deterring automated, low-effort attacks (script kiddies, mass scanning). Not defending against:
  - Targeted, sophisticated attacks
  - Compliance requirements (GDPR, PCI-DSS, etc.)
  - Nation-state adversaries
- **Acceptable risk**: If someone is determined enough, they'll get in. Security is about raising the bar to "not worth the effort."

Given this threat model, the security approach is layered: infrastructure-level hardening via Ansible, network-level filtering via the MikroTik router, and application-level authentication. Running applications in Kubernetes containers provides isolation boundaries between services—if one application is compromised, it doesn't automatically grant access to others or the host.

## Infrastructure Hardening

Security hardening is automated via Ansible and covers SSH access, service hardening, and automatic updates across hosts and the router.

**Raspberry Pi hosts**: SSH key-only authentication, automatic OS updates, firewall disabled (relying on network isolation). See `ansible/roles/sys/tasks/main.yml` and [Infrastructure Provisioning](01-infrastructure-provisioning.md) for details.

**MikroTik router**: Insecure services disabled, SSH key-only auth on all interfaces (WAN access gated by port knocking), Winbox/HTTP restricted to LAN, strong crypto enabled, automatic firmware updates. See `ansible/mikrotik-configure.yml` and [Infrastructure Provisioning](01-infrastructure-provisioning.md) for details.

### Remote Access

External SSH and VPN access to the homelab are gated at the router:

- **WireGuard VPN**: Preshared keys per peer, `/32` allowed-address per client. The VPN DNS record is not proxied through Cloudflare (direct UDP to WAN IP). VPN clients have full LAN access (including internal ingress services) because `wg0` is in the router's LAN interface list.
- **SSH port knocking**: 3-step TCP knock sequence with 5-second inter-step timeout. Successful completion grants 15 minutes of SSH access from the knocking IP. Knock ports are stored in `.envrc`, not in source.
- **SSH hardening**: Key-only authentication (`strong-crypto=yes`, `password-authentication=no`), forwarding restricted to local destinations only.

Configuration: `ansible/tasks/mikrotik-remote-access.yml`. Peer and knock port definitions: `ansible/inventory/group_vars/router.yaml`. See [Networking](04-networking.md#remote-access-vpn--ssh) for traffic flow.

### Network Filtering

The MikroTik router implements firewall rules that:

- **Allow external traffic only from Cloudflare IPs**: Incoming HTTPS from the internet is restricted to Cloudflare proxy IPs, then DNAT'd to the external Traefik VIP
- **Isolate cluster subnets**: Internal MetalLB service IPs (192.168.1.220-239) are not directly accessible from the WAN -- the router's default firewall drops all WAN traffic that isn't DSTNATed, and only the Cloudflare DNAT rule (managed by `ansible/files/cloudflare-firewall.rsc`) forwards to the external ingress VIP
- **Monitor egress to known threats**: A threat intelligence address list (managed by `ansible/files/threat-intel-firewall.rsc`) aggregates curated feeds (Spamhaus DROP/EDROP, abuse.ch Feodo Tracker) and logs new TCP connections from LAN devices to listed IPs. The list refreshes daily via scheduler. Port 22067 (Syncthing relay protocol) is excluded from logging because public relay pool IPs frequently appear in threat-intel feeds, generating false positives. The private Syncthing relay (`192.168.1.233`) eliminates this overlap for devices configured to use it.
- **Syncthing relay (WAN port 22067)**: DST-NAT forwards TCP 22067 from WAN to the private Syncthing relay at `192.168.1.233`. Token authentication on the relay prevents unauthorized use. Configured in `ansible/tasks/mikrotik-remote-access.yml`.

See [Networking](04-networking.md) for traffic flow and external access setup.

## Application Authentication

The homelab currently uses **per-application authentication** rather than a centralized authentication proxy. Each service handles its own auth (if required):

- **Jellyfin** (media server): Native user accounts and API tokens
- **Arr suite** (media management): Individual API keys and auth plugins
- **Kubernetes API**: Standard kubeconfig + certificate auth for kubectl access
- **Router access**: SSH key auth only (no password login)

### Centralized SSO Experiments

Two centralized authentication approaches were evaluated but not deployed:

1. **OAuth2-proxy** (lightweight ingress-based SSO): Tested as a middleware to provide centralized OAuth2/OIDC authentication. While functional for standard web applications, it introduced compatibility issues:
   - Not all services supported running behind an authentication proxy
   - Some clients (mobile apps, API consumers) couldn't use OAuth2-proxy flows
   - Operational overhead for managing a separate auth proxy
   - Better suited for unified SaaS platforms; overkill for diverse homelab services

2. **Teleport** (SSH bastion + SSO): Considered as a comprehensive access control layer but deferred due to:
   - Additional operational complexity
   - Better suited for larger teams than single-user homelab
   - Current SSH key management is sufficient for secure access

Both remain available if access control requirements change. For now, application-level authentication is simpler and aligns with the principle of keeping the homelab maintainable.

## Vulnerability Management

**Container image scanning (Trivy)**: Automated vulnerability scanning of container images was explored (`kube/observation/trivy/`) but abandoned due to lack of external communication or CI to automate remediation. Currently, container images are manually reviewed and updated periodically.

**Image update tracking (DIUN)**: A service to track available image updates was also tested but abandoned for the same reason — without automation to deploy updates, tracking becomes a manual workflow that could be handled by periodic manual checks.
