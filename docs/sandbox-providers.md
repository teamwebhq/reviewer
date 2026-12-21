# Sandbox provider comparison (researched 2026-12-16)

> **Decision (2026-12-21): Railway Sandboxes is the first sandbox plugin** (TypeScript, on Railway's SDK). Sandboxes stay pluggable, so the other providers here remain candidates for later plugins. The spike test matrix below is the milestone-0 plan, run on Railway.

Compared on what the reviewer needs: Docker Compose with databases, snapshots of a seeded state that many sandboxes can boot from, public preview URLs, long-running `claude -p`, a Python-drivable API, and egress control. Every claim comes from the provider's docs, changelog or forum. Rows marked † are unverified and are what the spike has to test.

| | Railway Sandboxes | Cloudflare Sandboxes | Fly.io Sprites 2 |
|---|---|---|---|
| Isolation | Full VM, root (likely) | microVM; Docker runs in a privileged container | VM (Firecracker on v1), root, systemd |
| Docker / compose | dockerd + compose preinstalled. **Open bug: `docker exec` enters the wrong filesystem, which breaks compose healthchecks and `depends_on: service_healthy`** (forum, Aug 2026, no workaround) | Docker-in-Docker with **`--iptables=false`**: no bridge networks, containers must use host networking. Compose is not documented and is effectively broken for normal compose files | dockerd via systemd, "runs without extra setup". **Reported on v1: `docker exec` fails (setns) on images that drop root (Postgres, Redis); only 16 of 41 capabilities available.** Unknown on v2 † |
| Max size | Pro: 24 vCPU / 24 GB; disk size undocumented † | 4 vCPU / 12 GB / **20 GB disk** | 16 vCPU / 32 GB / up to 1 TB disk (default 8/8/100) |
| Lifetime | Destroyed on idle timeout (up to 120 min, or disabled); exec keeps it alive | Lives while its Durable Object is active; work inside the container doesn't count, so we'd need keep-alives | No limit; sleeps when idle (configurable up to 24 h, or off); wakes in about 1–2 s |
| Snapshot | Full-disk checkpoint, server-side; Docker volumes presumably included †; same region only | Root filesystem snapshot (beta), 20 GB cap, 30-day expiry; Docker data dir capture † | Copy-on-write disk checkpoint in ~300 ms; Docker volumes on disk † |
| Booting many from one snapshot | Yes (create from checkpoint, fork) | Implied, not documented † | **Yes, built for it: fork one checkpoint into up to 10k Sprites** (max 30 operations/min) |
| Preview URL | Up to 10 HTTPS domains per sandbox, set at creation; requires `PRIVATE` network mode | Through our Worker; per-preview hostnames need a Cloudflare-managed custom domain | HTTPS URL per Sprite and per service; private to the org by default, can be made public |
| API from Python | HTTP exec API + GraphQL (no Python SDK, fine with `httpx`); async exec up to 7 days, resumable streams | **TypeScript only, and a Worker is required.** Python would need our own Worker in between | **Python SDK** + REST/OpenAPI; HTTP exec capped at 10 min, so long runs need WebSocket exec or services |
| Egress control | None built in; our own iptables/nftables in the VM † | Strong: off by default, allow-list of hosts/CIDRs (128 entries) | Strong: per-Sprite allow/deny by domain, method, path, CIDR, enforced outside the VM (but applies to the whole VM, not per container) |
| Pricing | ~$0.056/vCPU-h, ~$0.028/GB-h, active use only | Workers Paid $5/mo + ~$0.072/vCPU-h active, ~$0.009/GiB-h provisioned | $0.0385/CPU-h, $0.0219/GB-h while awake; $0.50/GB-month hot storage |
| Maturity | GA 2026-09-17; 4 regions | GA 2026-04; SDK 1.0 2026-09-30; snapshots in beta | v1 Jan 2026; v2 out of beta but **single region (iad)**, no SOC 2 yet |
| Open-source onboarding | Self-serve; Free tier too small, so Hobby+ needed | Paid plan + `wrangler deploy` + custom domain; Docker-in-Docker can't run locally | Self-serve; $5/mo Free plan allows 3 Sprites, 10 running at once by default |

## DigitalOcean (added 2026-12-21)

DigitalOcean has two candidates:

- **Harness Runtime** (part of Managed Agents; public preview since 2026-09-21): microVM sandboxes with an exec API, a Claude Code adapter, and full-machine checkpoints (disk *and* memory) with `fork --count N`. Egress is allow-listed by hostname. Sizes go up to 16 vCPU / 32 GB / 500 GB. **Not a fit today:**
  - the docs say live preview of a running app is not available (only an authenticated `doctl` port-forward);
  - Docker inside the sandbox is not documented;
  - new accounts are capped at 2 vCPU / 4 GB, and free accounts can't create sandboxes at all;
  - streaming exec is capped at 900 s.

  Worth watching: memory-inclusive checkpoint-and-fork is the closest match to our seeded-snapshot model of anything reviewed.
- **Plain Droplets** (KVM VMs): Docker and compose work without restrictions, snapshots capture the whole disk including `/var/lib/docker`, and they're cheap (4 vCPU / 8 GB ≈ $0.036 for 30 min, billed per second). But we would build everything a sandbox product gives us:
  - exec over SSH / cloud-init;
  - preview URLs with our own wildcard DNS + TLS (Caddy);
  - egress filtering in the VM (Cloud Firewalls are IP/port only);
  - a reaper for leaked Droplets.

  Boots from snapshots take tens of seconds to minutes (unverified), not sub-second forks. New accounts are limited to 3–10 Droplets, and you can create at most 10 at a time.

Droplets point to a provider type we should support anyway: a **generic "VM over SSH" provider**. The control plane SSHes into a VM and runs Docker itself; small cloud-specific hooks create the VM, delete it, and snapshot it. DigitalOcean, Hetzner, AWS or someone's own server would each be a few dozen lines. Docker restrictions don't exist on a real VM, which makes it the most compatible option. Its weak points are speed and how much plumbing we own. It's a good second provider for open-source users, not the first.

## Takeaways

- **Cloudflare is out for v1.** Its Docker runs without iptables, so ordinary compose files with bridge networks don't work. Disk and snapshots are capped at 20 GB, and it would put a TypeScript Worker in the middle of a Python project. It's the best of the three on egress control, but that doesn't make up for the rest.
- **Railway and Fly both have a reported `docker exec` problem.** That's the single biggest risk for a compose app with databases: healthchecks, `pg_isready`, and `docker compose exec` for seeding and migrations all depend on it. Railway's is confirmed and open; Fly's was reported on Sprites 1 and is unknown on Sprites 2.
- **Fly Sprites 2 matches the design more closely:**
  - forking one seeded checkpoint into many sandboxes is its headline feature;
  - much larger disks;
  - a Python SDK;
  - platform-enforced egress.

  Its costs are one region, a 10-minute cap on HTTP exec, and a newer v2.
- **Railway is the safer platform on maturity and regions**, and the user already runs the control plane there. But it would need our own egress firewall, and it has the open healthcheck bug.

## Recommendation

Run the same half-day spike on **Fly Sprites 2 and Railway** before picking one. The provider interface means the first choice is reversible. Lean towards **Fly Sprites 2** as the first provider if its Docker passes. The control plane can stay on Railway either way.

### Spike test matrix (identical on both)

1. `docker compose up` of `examples/todo-compose` (Postgres + Redis + web, bridge network, `depends_on: service_healthy`).
2. `docker compose exec db pg_isready`, and `docker compose exec -T db psql < seed.sql`, against an image that drops root.
3. Seed 5 GB of data → `docker compose stop` → checkpoint → boot 3 sandboxes from it in parallel → confirm the data is intact in each. Time checkpoint, restore and `compose up`.
4. Public preview URL to the web container; Playwright screenshot of it.
5. `claude -p` running 15+ minutes, detached, with output streamed back and the sandbox kept alive.
6. Egress: allow-list `api.anthropic.com` + `github.com` for the agent; block everything else from the compose containers (Fly: platform policy + in-VM nftables; Railway: in-VM nftables only).
7. Measure cost per job.

### Results on Railway (2026-12-21)

Run on `examples/todo-compose` in `europe-west4`, with an 8 vCPU / ~7 GB sandbox, through the Railway CLI.

| Test | Result |
|---|---|
| 1. Compose with healthchecks and `service_healthy` | Pass |
| 2. `compose exec` | Pass. The reported `docker exec` bug did not reproduce |
| 3. Seeded checkpoint, 5M rows / 4.9 GB in Postgres | Pass. Stop + checkpoint took 59 s. Three parallel boots took 4 s each, then 19–26 s for `compose up` plus a full table scan, with all data intact |
| 4. Public URL and Playwright screenshot | Pass, also with container egress blocked |
| 5. `claude -p` for 15+ minutes | Pass for the part that depends on Railway: a silent 16-minute command finished in a sandbox with a 10-minute idle limit, kept alive by the plugin's heartbeat. Claude itself has only done short runs |
| 6. Egress | Partial. An nftables forward rule blocks direct container egress; the host still reaches GitHub and Anthropic. The allow-listing proxy is not tested. Containers can still resolve DNS, and the rules are lost on checkpoint restore |
| 7. Cost per job | **Not measured yet** |

MariaDB and the heavy real-world app have not been tested either.

### If `docker exec` stays broken on a provider

Generic mitigations in the reviewer itself, not per repo:
- run `ready` checks from the VM over TCP/HTTP instead of through exec;
- generate a compose override that turns exec-based healthchecks into the host-side waits above;
- run seed and migration commands through `docker compose run` (a new container) instead of `exec`.

These would work, but they change how users' compose files behave, so they're a fallback, not the plan.
