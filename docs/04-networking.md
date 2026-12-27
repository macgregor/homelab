---
name: networking
description: >
  Load this document when working with MetalLB, ingress controllers, DNS configuration,
  TLS setup, Cloudflare integration, network topology, traffic flow, or external access.
categories: [kubernetes, networking, infrastructure]
tags: [metallb, ingress, dns, tls, cloudflare, network-topology, load-balancer]
related_docs:
  - docs/00-getting-started.md
  - docs/02-rpis-and-k3s.md
  - docs/appendix/mikrotik-routeros.md
complexity: advanced
---

# Networking

This document covers network topology, DNS architecture, load balancing, ingress routing, TLS, and authentication for the homelab. For the hardware overview, see [Getting Started](00-getting-started.md). For k3s server flags that disable built-in networking components, see [RPis and k3s](02-rpis-and-k3s.md#why-k3s).

## Network Topology

```mermaid
graph TD
    subgraph WAN
        User([User])
        CF{Cloudflare<br/>DNS + Proxy}
    end
    subgraph LAN [LAN - 192.168.1.0/24]
        Modem[Modem - BGW210<br/>IP Passthrough]
        Router{MikroTik RB5009UPr+S+IN<br/>Router/Switch/PoE<br/>192.168.1.1}
        AP[TP-Link EAP723<br/>WiFi AP<br/>192.168.1.2]
        Synology[Synology NAS<br/>192.168.1.200 / .201]
        subgraph Cluster [k3s Cluster]
            M1[k3-m1 control-plane<br/>192.168.1.210]
            N1[k3-n1 worker<br/>192.168.1.211]
            MetalLB{MetalLB<br/>192.168.1.220-239}
        end
    end
    User --> CF
    CF -->|HTTPS 443| Modem
    Modem -->|IP Passthrough| Router
    Router -->|Firewall: only<br/>Cloudflare IPs| MetalLB
    Router -->|PoE| AP
    Router -->|PoE| M1
    Router -->|PoE| N1
    Router --> Synology
```

All devices have static IPs: infrastructure devices (Pis, Synology, AP) via DHCP reservations on the router; Kubernetes services via MetalLB. The Pis and AP are powered via PoE directly from the router. MetalLB advertises service IPs on the LAN via ARP (L2 mode), making Kubernetes services reachable as first-class LAN devices.

## Traffic Flow

### External Request (Internet -> Service)

```
User -> Cloudflare DNS (resolves to WAN IP)
     -> Cloudflare Proxy (HTTPS termination + re-encryption)
     -> Router (firewall allows Cloudflare IPs only)
     -> DNAT to 192.168.1.220:443 (traefik-external LB)
     -> Traefik matches the Gateway listener (SNI/Host) and HTTPRoute -> Service -> Pod
```

### Internal Request (LAN -> Service)

```
LAN client -> Router DNS (resolves *.matthew-stratton.me to MetalLB IP via static entries)
           -> 192.168.1.221 (traefik-internal LB)
           -> Traefik matches the Gateway listener (SNI/Host) and HTTPRoute -> Service -> Pod
```

The router's static DNS entries resolve `*.matthew-stratton.me` domains to the appropriate MetalLB IPs, so LAN clients reach internal services directly without going through Cloudflare or requiring hairpin NAT.

### Remote Access (VPN + SSH)

Remote access uses two mechanisms, both configured in `ansible/tasks/mikrotik-remote-access.yml`:

- **WireGuard VPN**: Full-tunnel VPN on the router (UDP 51820). Clients get IPs on `10.100.0.0/24` and have full LAN access -- the `wg0` interface is a member of the router's LAN interface list, so VPN traffic is treated as LAN traffic. This means VPN clients can reach all internal ingress services, NAS shares, and other LAN resources. Peer definitions are in `ansible/inventory/group_vars/router.yaml`.
- **SSH ProxyJump**: SSH to internal hosts via the router as a jump host. Port knocking (3-step sequence) gates WAN SSH access; LAN SSH is always open. SSH config aliases (`homelab-jump`, `k3-m1-remote`, `synology-remote`) are in `~/.ssh/config`.

A separate Cloudflare DDNS record (`vpn.*`, not proxied) resolves to the WAN IP for VPN and SSH endpoints. See [Security](05-security.md#remote-access) for hardening details.

## DNS

DNS uses two layers: the router handles LAN split-horizon DNS, and k3s's bundled CoreDNS handles cluster DNS (`cluster.local`). Public DNS is managed on Cloudflare.

### Cloudflare (Public DNS)

Cloudflare manages the `matthew-stratton.me` zone. Public A records point to the router's WAN IP. Dynamic DNS is configured to update Cloudflare when the WAN IP changes (see MikroTik configuration for DDNS setup).

Cloudflare also acts as a reverse proxy for internet-facing services -- external HTTPS traffic passes through Cloudflare before reaching the cluster. The router firewall only accepts traffic from Cloudflare's IP ranges.

### CoreDNS (Cluster DNS)

k3s's bundled CoreDNS handles in-cluster DNS (`cluster.local`). It forwards unknown queries to the node's `/etc/resolv.conf`, which points to the router (`192.168.1.1`). This means pods resolving `*.matthew-stratton.me` go through the router's static DNS entries -- same split-horizon behavior as LAN clients.

### Router Static DNS (LAN Split-Horizon)

The router maintains static DNS entries that map `*.matthew-stratton.me` domains to their MetalLB IPs. These entries are managed by `scripts/homelab-sync-dns.sh`, which scans Ingress resources and writes to `ansible/inventory/group_vars/router.yaml`. Apply with `cd ansible && ansible-playbook mikrotik-configure.yml`.

The `router_dns_hosts` list supports manually-added entries above the `# auto-managed below` marker. The sync script preserves these and only replaces entries below the marker. This is used for services that need split-horizon DNS but aren't Ingress resources (e.g., `relay.matthew-stratton.me` for the Syncthing relay).

Internal services have no public DNS records. LAN clients resolve them via the router (which is the DHCP-pushed DNS server). Pods resolve them via CoreDNS -> router forwarding.

#### CNAME-based resolution (Cloudflare HTTPS RR workaround)

Split-horizon DNS entries use CNAME records pointing to `.homelab` targets rather than direct A records. This works around Cloudflare's HTTPS Resource Records (RFC 9460).

**The problem**: Cloudflare automatically serves HTTPS RRs for proxied domains containing `ipv4hint`/`ipv6hint` fields that point to Cloudflare's proxy IPs. Modern browsers (Firefox, Chrome) query for HTTPS RRs and prefer these hints over A/AAAA records. RouterOS cannot create static HTTPS RR entries (it only supports A, AAAA, CNAME, FWD, MX, NS, NXDOMAIN, SRV, TXT), so HTTPS RR queries pass through to upstream DNS and return Cloudflare's hints -- bypassing split-horizon DNS entirely. The browser connects to Cloudflare instead of the local ingress.

**The fix**: Each hostname is a CNAME to a `.homelab` target that only exists on the router:

```
jellyfin.matthew-stratton.me  CNAME → ingress-external.homelab
ingress-external.homelab      A     → 192.168.1.220
ingress-external.homelab      AAAA  → ::1
```

Because CNAME applies to all query types, the HTTPS RR query follows the chain to `ingress-external.homelab` -- a name no upstream DNS server has heard of. The query returns empty, and the browser falls back to the A record.

Three CNAME targets cover all services:

| Target | IP | Used by |
|--------|----|---------|
| `ingress-external.homelab` | 192.168.1.220 | Internet-facing services (jellyfin, seerr) |
| `ingress-internal.homelab` | 192.168.1.221 | LAN-only services (grafana, sonarr, etc.) |
| `syncthing-relay.homelab` | 192.168.1.233 | Syncthing relay |

The CNAME is transparent to users -- browser URLs, TLS certificate validation, and the `router_dns_hosts` data model are all unchanged.

### Local Client DNS (Split DNS)

A NetworkManager dispatcher script ([`scripts/homelab-split-dns.sh`](../scripts/homelab-split-dns.sh)) handles VPN scenarios for Linux workstations with `systemd-resolved`. When a VPN reconnects with a catch-all `~.` routing domain, it can override the default DNS, causing homelab domains to fail. The script probes the router to detect the home network, then configures `~matthew-stratton.me` and `~homelab` routing domains via `resolvectl` to direct matching queries to the router. It works across connection types (wifi, ethernet, thunderbolt dock), is inert off the home network, and survives VPN reconnects.

**Both routing domains are required.** The router answers `matthew-stratton.me` names with a CNAME to `<ingress>.homelab` (see the CNAME table above), and `systemd-resolved` resolves that target as a *separate* query. Routing only `~matthew-stratton.me` leaves `.homelab` to the VPN, which returns NXDOMAIN and negative-caches it. The symptom is distinctive and easy to misread: names resolve fine right after `resolvectl flush-caches`, then fail at random once something re-poisons the target, and `getent` may still succeed while `resolvectl query` fails.

Install it as a dispatcher hook:

```bash
sudo install -m 755 -o root -g root scripts/homelab-split-dns.sh \
    /etc/NetworkManager/dispatcher.d/50-homelab-split-dns
```

**Why the script conditionally re-adds `~.`:** `systemd-resolved` turns a link's `DefaultRoute` implicitly *off* as soon as that link carries a route-only domain other than `~.`. With a VPN up that is the desired split -- homelab names go to the router, everything else goes to the tunnel. With no VPN it would strand general DNS: no link would be a default route, and Fedora compiles in no fallback servers (`FallbackDNS=` is empty), so every non-homelab lookup fails outright rather than degrading. The script therefore checks whether another link has already claimed `~.` and only gives up the default route when one has.

Verify the split after a VPN reconnect -- `resolvectl query` reports which link answered:

```bash
resolvectl query jellyfin.matthew-stratton.me  # -> link: <lan iface>
resolvectl query google.com                    # -> link: tun0 (when on VPN)
```

`resolvectl` caches negative answers, so a name that failed while DNS was misconfigured keeps failing after the fix. Run `resolvectl flush-caches` before concluding an entry is wrong.

## Router Configuration (MikroTik)

The MikroTik RB5009UPr+S+IN is provisioned via Ansible with system configuration, DHCP, DNS, and service hardening. Two playbooks handle setup:

- **`mikrotik-bootstrap.yml`** (one-time): Migrates from factory defaults (192.168.88.0/24) to 192.168.1.0/24, creates SSH user with key auth
- **`mikrotik-configure.yml`** (idempotent): Configures system identity, DHCP pool (192.168.1.50-199), DNS (1.1.1.1), static DHCP leases for infrastructure, service hardening, auto-update scheduling, Cloudflare firewall rules, threat intelligence monitoring, DDNS, WireGuard VPN, and SSH port knocking

The router ships with a factory-default firewall (NAT masquerade, input/forward chains). The configure playbook adds Cloudflare-specific rules: a DNAT rule forwarding port 443 traffic from Cloudflare IPs to the external ingress VIP (`192.168.1.220`), and a forward-accept rule placed before the default drop-all rule. It also deploys a threat intelligence script (`ansible/files/threat-intel-firewall.rsc`) that fetches curated IP blocklists (Spamhaus DROP/EDROP, abuse.ch Feodo Tracker) and logs egress connections to listed destinations. Both the Cloudflare IP address list and threat-intel address list are maintained by scheduled scripts on the router.

#### DNS-over-HTTPS trust (SSL.com roots)

The router resolves via Cloudflare DoH with `verify-doh-cert=yes`, but RouterOS's built-in trust store lacks the SSL.com roots Cloudflare chains to, so they are imported by `mikrotik-configure.yml` from the `router_doh_certs` list in `ansible/inventory/group_vars/router.yaml` (cert files in `ansible/files/`). RouterOS does **not** fall back to plain DNS when DoH fails, so a CA change on Cloudflare's side takes down all LAN DNS ("Wi-Fi connects but no internet", bad clock on the AP, `ssld,error ... no trusted CA certificate found` in the router log).

- Current chain: `cloudflare-dns.com` -> `SSL.com TLS Issuing ECC CA R2` -> **`SSL.com TLS ECC Root CA 2022`** (self-signed root; Cloudflare serves a SecureTrust cross-signed copy of it). The legacy `SSL.com Root Certification Authority ECC` is kept imported for rollback safety.
- Inspect Cloudflare's chain: `openssl s_client -connect cloudflare-dns.com:443 -servername cloudflare-dns.com -showcerts`. Take the self-signed root from a trusted source (e.g. `trust extract` on Fedora) and verify its SHA-256 against SSL.com's published value, not the cross-signed copy the server sends.
- Apply just this part: `cd ansible && ansible-playbook mikrotik-configure.yml --tags doh`.
- Emergency restore of DNS if DoH breaks again: `ssh router '/ip dns set use-doh-server=""'` (plain `servers=`), then fix the cert and re-run the playbook.
- New `*.pem` files may be hidden by a global gitignore; use `git add -f`.

Node-level firewalls are disabled -- `firewalld` is masked on all nodes via Ansible. k3s manages its own iptables rules.

## MetalLB

[MetalLB](https://metallb.universe.tf/) provides load balancer IPs for Kubernetes services on bare-metal. It runs in L2 (ARP) mode, announcing service IPs on the LAN so the router and other devices can reach them.

Configuration:
- **IP pool**: `192.168.1.220-239` (defined in `kube/sys/metallb/addresspool.yml`)
- **Mode**: L2Advertisement
- **Chart**: Bitnami MetalLB via Helmfile (`kube/sys/metallb/helmfile.yaml`)

Services request a specific IP from the pool using `spec.loadBalancerIP` in their Service definition. The pool must not overlap with the router's DHCP range.

Current allocations include `192.168.1.220` (traefik-external), `192.168.1.221` (traefik-internal), and `192.168.1.233` (syncthing-relay). See individual app `network.yml` files for the full list.

## Ingress (Gateway API on Traefik)

Traffic enters through two self-managed Traefik releases acting as Gateway API controllers (replaced ingress-nginx, which was archived upstream, in 2026-12; the migration record is in [ingress-nginx and k3s Upgrades](10-ingress-nginx-and-k3s-upgrades.md)). k3s's own packaged Traefik stays disabled (`--disable traefik`): it is a single instance and we need separate external and internal controllers on separate VIPs.

| | External | Internal |
| - | -------- | -------- |
| Helm release (namespace `traefik`) | `traefik-external` | `traefik-internal` |
| GatewayClass | `traefik-external` | `traefik-internal` |
| Gateway (`kube/sys/traefik/<class>/gateway.yml`) | `external` | `internal` |
| LoadBalancer IP (MetalLB) | `192.168.1.220` | `192.168.1.221` |
| Hosts | jellyfin, seerr, synology | the 11 LAN-only apps |
| Access log to VictoriaLogs | yes (`log_type:traefik_access`) | no |

Each release has its own GatewayClass because the class is cluster-scoped and both releases share the namespace; the chart's default Gateway is off and our own Gateways are applied by the `traefik-<class>-deploy` just recipes. The Gateway API CRDs (standard channel, v1.7.0, the version Traefik 3.8 supports) are installed with `just gateway-api-deploy`.

**How a host is exposed.** Each Gateway has one HTTPS listener per hostname (port 8443, the entrypoint's container port; the Service exposes 443). cert-manager's gateway-shim (`enableGatewayAPI` in `kube/sys/cert-manager/helm-values.yml`) reads the Gateway's `cert-manager.io/cluster-issuer` annotation and creates one Certificate per listener (`<name>-tls`, in the `traefik` namespace). The app's `network.yml` carries an `HTTPRoute` with `parentRefs` to the Gateway (name `internal`/`external`, namespace `traefik`) and, where needed, a Traefik `Middleware`. To add an app: add a listener to the right `gateway.yml` (and `just traefik-<class>-deploy`), add the HTTPRoute to the app's `network.yml`, run `./scripts/homelab-sync-dns.sh`. One Gateway has one issuer, so a staging cert for one host needs its own Gateway (see `kube/demo/*/network.yml`).

**Client-facing TLS.** Listener `tls.options` set TLS 1.2 minimum and an AEAD-only cipher list (ChaCha20 first). Go's TLS stack already prefers ChaCha20 on CPUs without AES hardware, so the order mostly documents intent. The Gateway listener ignores Traefik's default TLSOption, so the options must be repeated on every listener. Verify with `openssl s_client -tls1_2 -cipher ECDHE-RSA-AES128-SHA` (must fail).

**HTTP to HTTPS.** Done by the Traefik entrypoint (`ports.web.http.redirections` in the helm values), so no HTTP listener or route is needed.

**Request body limits.** Gateway routes have no default limit, so every route carries an explicit `Middleware` (`buffering.maxRequestBodyBytes`) referenced from the HTTPRoute with an `ExtensionRef` filter (needs `providers.kubernetesCRD.enabled`). Defaults follow the old nginx default: 1 MiB per app, raised for jellyfin and mealie (20 MiB) and foundry-vtt (32 MiB). **synology-dsm deliberately has no limit** because DSM is a file manager. Raise a limit by editing the Middleware in that app's `network.yml` when a legitimate upload needs it.

**Timeouts.** Nothing to configure: Traefik applies no read timeout to silent backend responses or idle websockets (tested to 200 s), so the old nginx `proxy-read-timeout: 3600` annotations have no equivalent (jellyfin, syncthing-relay, DSM).

**Client IP.** Traffic arrives through Cloudflare's reverse proxy, so the TCP peer is a Cloudflare address (or the node, after kube-proxy SNAT with `externalTrafficPolicy: Cluster`). The real client is only in `X-Forwarded-For` / `CF-Connecting-IP`; proxy protocol is not used and nothing at the cluster level depends on the real client IP.

**Internal access control** is at the router: the internal VIP is only reachable from the LAN interface list, which includes `wg0` (WireGuard), so VPN clients have the same access as LAN clients.

### Backend TLS to the NAS (ARM / ChaCha20)

The RPi 4B's Cortex-A72 CPU lacks hardware AES acceleration (ARMv8 crypto extensions are not exposed by the kernel). Without it, ChaCha20-Poly1305 is roughly 5x faster than AES-256-GCM in software:

| Cipher | Throughput (16KB blocks) |
| ------ | ----------------------- |
| ChaCha20-Poly1305 | ~358 MB/s |
| AES-128-GCM | ~77 MB/s |
| AES-256-GCM | ~65 MB/s |

DSM speaks HTTPS on port 5001, and left alone the NAS and Traefik negotiate TLS 1.3 with AES-256-GCM, the slowest option here. `kube/app/synology-dsm/network.yml` therefore has a `BackendTLSPolicy` on the Service with `traefik.io/tls-min-version`/`tls-max-version: VersionTLS12` and a ChaCha20-only `tls-cipher-suites`. It also validates the NAS certificate (`validation.hostname` + `wellKnownCACertificates: System`), which works because DSM serves a Let's Encrypt cert for `synology.matthew-stratton.me` (see [Synology DSM TLS](#synology-dsm-tls-acmesh)). **A valid NAS cert is therefore required**: if the acme.sh renewal breaks, DSM returns 500 from Traefik (`x509: certificate has expired` in the Traefik log). The old nginx setup skipped verification and hid an expired cert for 11 months (2026-12 incident below). Traefik's Gateway provider supports no other way to pass a ServersTransport to a Service backend (only `traefik.io/service.nativelb` is a Service annotation).

### Web application firewall (decision record)

Recorded so the decision can be revisited without redoing the research.

**What existed (ingress-nginx, until 2026-12):** ModSecurity with OWASP CRS on the external controller only, in `DetectionOnly` mode (nothing is blocked). Over a 14-day window it logged 20 events, all rule 930130 (restricted file access) for `/.env` and `/.git/config` probes against jellyfin and seerr, all of which already returned 404 or 307. The only other control was a user-agent block list, which was a WAF-style feature and is dropped along with it. Cloudflare and the router firewall are the real first line of defense (bot and user-agent filtering belongs in Cloudflare rules).

**Decision (2026-12): the replacement ingress controller (Traefik) is run without a WAF.** The per-request access log (path, status, host, client, User-Agent) is shipped to VictoriaLogs (`log_type:traefik_access`, fields under `traefik.*`) so probe patterns can still be reviewed, and a pattern worth blocking becomes a Cloudflare rule at the edge (or, if it must be blocked in-cluster, a high-priority Traefik router matching the path or header that routes to `noop@internal`, proven during the spike).

**Why it was dropped:** the candidate replacement (Traefik) has no usable open-source ModSecurity/CRS path that fits a 4GB/8GB Pi cluster:

| Approach | Result |
| -------- | ------ |
| Traefik's built-in `modsec` option | Requires commercial Traefik Hub |
| Coraza WASM plugin (`coraza-http-wasm-traefik`) | Works and can flip from log-only to blocking with no restart, but the WASM filter is instantiated **per router**: ~905Mi for ~20 routers on the internal instance, ~435Mi for only the 3 external hosts. Not viable. It also bundles no CRS (rules are hand-written SecLang). |
| One shared WAF pod + forwarding plugin (`madebymode/traefik-modsecurity-plugin` with the `owasp/modsecurity-crs` nginx image) | **Works and is the design to use if a WAF is wanted again.** Traefik stayed at ~33Mi and the WAF pod at ~32Mi. Full CRS 4.x; `MODSEC_RULE_ENGINE=DetectionOnly` logs (audit log is JSON on the pod's stdout) and `=On` blocks (403) after a pod restart. |

**Limitations of the shared-WAF design (if revisited):**
- Adds about 57ms per request on the Pi, so use it on the external class only.
- WAF pod down means every request through the controller returns 502 (no fail-open seen); run 2 replicas.
- The plugin's `maxBodySize` is a hard cap (a 19MB POST got 413 with a 10MB cap); set it at or above the largest legitimate upload.
- It attaches at the entrypoint, so exempting a host (DSM used to opt out of ModSecurity) needs a separate entrypoint or a WAF-side exclusion.
- A WAF has to be an entrypoint middleware; per-route attachment would instantiate it per router (the memory problem above).
- Use the dated image tag (`owasp/modsecurity-crs:<version>-nginx-<date>`); the bare version tag does not exist.

The Syncthing GUI (`syncthing.matthew-stratton.me`) is served by the internal Gateway for LAN-only access to the always-on sync node's web interface.

## TLS

### Kubernetes TLS (cert-manager)

[cert-manager](https://cert-manager.io/) automates TLS certificate issuance for Kubernetes ingresses. It uses LetsEncrypt with Cloudflare DNS-01 challenges -- no HTTP-01 challenge is needed since DNS validation works regardless of whether the service is internet-accessible.

Two ClusterIssuers are configured:
- **`letsencrypt`** -- Production issuer, used by default
- **`letsencrypt-staging`** -- For testing (avoids rate limits)

The default issuer is set in cert-manager's Helm values (`defaultIssuerName: letsencrypt`), so ingresses get TLS certificates automatically without explicit annotations. Ingresses that need staging certs override with `cert-manager.io/cluster-issuer: "letsencrypt-staging"`.

Cloudflare API credentials (`CF_EMAIL`, `CF_API_KEY`) are injected via `envsubst` from `.envrc` into the ClusterIssuer manifests during deployment.

Configuration lives in `kube/sys/cert-manager/`.

### Synology DSM TLS (acme.sh)

The Synology NAS has its own LetsEncrypt certificate for the DSM web UI, managed separately from cert-manager using [acme.sh](https://github.com/acmesh-official/acme.sh) with Cloudflare DNS validation.

A scheduled task in DSM Control Panel periodically runs a renewal script:

- **Script**: `/var/services/homes/certadmin/cert-renew.sh`, source in `kube/app/synology-dsm/cert-renew.sh`; secrets in `cert-renew.env` next to it (Cloudflare API token, DSM password)
- **Synology user**: `certadmin` -- a dedicated DSM user the script uses to update the certificate in DSM
- **Scheduled task**: Runs as the `root` system user
- **Cloudflare auth**: The script needs a [Cloudflare API token](https://github.com/acmesh-official/acme.sh/wiki/dnsapi#dns_cf) -- if renewal breaks, this is the most likely cause

**2026-12 incident:** DSM served a cert that expired 2026-01-10 for ~11 months (undetected: ingress-nginx ran with `proxy-ssl-verify: off`; it surfaced when a validating `BackendTLSPolicy` in the Gateway API spike rejected the backend). acme.sh had been renewing fine (new cert on disk 2026-11-01) but the `--deploy` into DSM had not taken effect since the last manual run on 2025-10-12; the exact failure was never captured (no logging). Running the deploy step by hand succeeded, so credentials and the DSM API were fine. The script is now version-controlled at `kube/app/synology-dsm/cert-renew.sh` (push with `just synology-dsm-cert-script-deploy`, test with `synology-dsm-cert-script-run`, read the log with `synology-dsm-cert-log`, check expiry with `synology-dsm-cert-status`; credentials are NOT in git, they live only on the NAS in `/var/services/homes/certadmin/cert-renew.env`, mode 600). The script `cert-renew.sh` was rewritten to renew when due and then deploy whenever the cert in DSM (`/usr/syno/etc/certificate/_archive/Rf2imn/cert.pem`) differs from acme.sh's, appending output to `/var/services/homes/certadmin/cert-renew.log` (last 200 lines kept). Previous version kept as `cert-renew.sh.pre-2026-12-27`. The next scheduled renewal (due 2026-12-30) is the first real exercise of the new script: check the log afterwards. Do not rely on the old `renew && deploy` chain: acme.sh exits 2 when not yet due, which skips the deploy.

Troubleshooting:
- Check `/var/services/homes/certadmin/cert-renew.log` first (script output of the last runs)
- Add `--debug 2` to the acme.sh commands in the renewal script for verbose output
- SSH access requires `sudo su` to interact with the scheduled task or script
- Upgrade acme.sh (as root): `/usr/local/share/acme.sh/acme.sh --force --upgrade --nocron --home /usr/local/share/acme.sh`

Reference: [Synology DSM 7 with LetsEncrypt and DNS Challenge](https://dr-b.io/post/Synology-DSM-7-with-Lets-Encrypt-and-DNS-Challenge)

## References

- [Traefik Gateway API reference](https://doc.traefik.io/traefik/reference/routing-configuration/kubernetes/gateway-api/)
- [Gateway API](https://gateway-api.sigs.k8s.io/)
- [cert-manager Gateway usage](https://cert-manager.io/docs/usage/gateway/)
- [MetalLB L2 mode](https://metallb.universe.tf/concepts/layer2/)
- [cert-manager ACME ingress tutorial](https://cert-manager.io/docs/tutorials/acme/ingress/)
- [acme.sh Cloudflare DNS API](https://github.com/acmesh-official/acme.sh/wiki/dnsapi#dns_cf)

## Related Documentation

- [Getting Started](00-getting-started.md) -- Hardware details, software stack overview
- [RPis and k3s](02-rpis-and-k3s.md) -- k3s configuration, disabled components (Traefik, ServiceLB)
- [Persistence](03-persistence.md) -- Synology NAS storage configuration
- [Security](05-security.md) -- Authentication and access control
- [Observability](06-observability.md) -- Logging and monitoring
