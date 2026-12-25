# Self-Hosted `iroh-relay` DMZ Deployment Guide

This bundle deploys a generic, hardened `iroh-relay` node for OpenMapZIM / TerraZIM peers using custom relay routing (`--custom-relay-url` / `OPENMAPZIM_CUSTOM_RELAY_URL`) and optional custom ALPN isolation (`--custom-alpn` / `OPENMAPZIM_CUSTOM_ALPN`).

---

## 1. Network Isolation & DMZ VLAN Architecture

Place the relay host or VM on a dedicated **untrusted DMZ VLAN** with **zero Layer-2 or Layer-3 reachability** into internal LANs, management networks, or storage subnets:

- **Inbound allowed from WAN / Internet:**
  - `443/tcp` (Built-in Let's Encrypt TLS-ALPN-01 + HTTPS/WebSocket `/relay`)
  - `7842/udp` (QUIC Address Discovery / STUN reflection directly to `iroh-relay`)
- **Outbound allowed from DMZ Relay:**
  - Public Internet / WAN only (DNS/ACME as needed)
  - **Explicitly DENY all RFC1918, loopback, link-local, and CGNAT egress** from the relay container and DMZ VLAN so a compromised relay cannot pivot or probe internal hosts.

### Example `nftables` RFC1918 / LAN Egress Denial Rule

```nft
table inet dmz_relay_egress {
  chain forward_or_output {
    type filter hook output priority 0; policy accept;
    oifname "lo" accept
    ct state established,related accept
    ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10 } drop
    ip6 daddr { fc00::/7, fe80::/10 } drop
  }
}
```

---

## 2. Port Summary

| Port | Protocol | Component | Purpose |
| --- | --- | --- | --- |
| `3340` | TCP | `iroh-relay` (internal) | HTTP/WebSocket relay control & fallback forwarding (fronted by Caddy TLS on `443/tcp`) |
| `7842` | UDP | `iroh-relay` (direct) | QUIC Address Discovery (QAD / STUN) for NAT hole-punching |
| `443` | TCP | Caddy | Public TLS termination (`https://relay.example.org`) |

---

## 3. Why `iroh-relay` Stays Warm (No Scale-to-Zero Suspend)

Unlike stateless HTTP APIs, **`iroh-relay` is a stateful WebSocket rendezvous server**:

1. Every online peer holds a long-lived multiplexed WebSocket/HTTP connection to its home relay so other peers can reach its `EndpointId` and coordinate QUIC hole-punching at any instant.
2. In steady state, `iroh-relay` consumes only **~30–50 MiB RAM** while holding hundreds of peer sessions warm.
3. Using request-triggered scale-to-zero or idle container suspension **breaks mesh availability**: suspending the container severs all active WebSockets, drops peer presence, forces every peer to miss rendezvous packets, and triggers cold-start reconnection storms.
4. Keep `restart: unless-stopped` with no idle sleep/suspend policy.

---

## 4. Example `relay.toml` (Access Lockdown, Rate Limits & Built-In TLS-ALPN-01)

`iroh-relay` natively handles Let's Encrypt **TLS-ALPN-01** on `443/tcp` (no port `80/tcp` forward required), supports `[access].shared_token` / `allowlist` access restrictions, and enforces per-client token-bucket limits (`[limits.client.rx]`) so the relay acts as a lightweight hole-punching lighthouse without becoming an open bulk-data proxy.

Create `relay.toml` alongside `docker-compose.yml` (if you do not use `access.shared_token`, omit the `[access]` block and `IROH_RELAY_ACCESS_TOKEN`):

```toml
enable_relay = true
enable_quic_addr_discovery = true
http_bind_addr = "127.0.0.1:3340"

[access]
# Override at runtime via untracked .env (`IROH_RELAY_ACCESS_TOKEN=...`), never commit secrets to Git.
shared_token = ["replace-via-env"]

[limits]
accept_conn_limit = 20.0
accept_conn_burst = 50

[limits.client.rx]
bytes_per_second = 65536
max_burst_bytes = 262144

[tls]
cert_mode = "LetsEncrypt"
hostname = "relay.example.org"
contact = "admin@example.org"
prod_tls = true
# On dual-stack Linux hosts, bind "[::]:443" and "[::]:7842" (with net.ipv6.bindv6only=0)
# to serve both IPv4 and IPv6 relay/QAD clients on the same ports.
https_bind_addr = "0.0.0.0:443"
quic_bind_addr = "0.0.0.0:7842"
cert_dir = "/var/lib/iroh-relay/certs"
```

Store `IROH_RELAY_ACCESS_TOKEN=<generated-secret>` in an untracked `.env` (`chmod 600`), then launch:

```bash
mkdir -p certs && docker compose up -d
```

Point authorized `openmapzim-iroh` clients at the relay (keeping public defaults on free n0 relays by leaving `OPENMAPZIM_CUSTOM_RELAY_URL` unset):

```bash
OPENMAPZIM_CUSTOM_RELAY_TOKEN="<generated-secret>" \
openmapzim-iroh \
  --relay-mode default \
  --network-mode internet_mesh \
  --custom-relay-url https://relay.example.org \
  --custom-alpn /openmapzim/custom/1 \
  --strip-private-addrs
```
