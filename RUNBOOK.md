# SpecReceipt runbook

Public surfaces (after this publish):

- Repo: https://github.com/blickytradezfx/specreceipt
- Pages: https://blickytradezfx.github.io/specreceipt
- Receipts base: https://blickytradezfx.github.io/specreceipt/receipts
- OCI image: `ghcr.io/blickytradezfx/specreceipt:0.1.0`
- MCP Registry name: `io.github.blickytradezfx/specreceipt`

The daily collect now runs in GitHub Actions (`.github/workflows/collect-pages.yml`, 15 9 * * * UTC ≈ 4:15 AM America/New_York in winter) and deploys the static receipts layer to Pages. The box no longer has to be up for the archive to grow.


Nothing in this file is permission to create accounts, publish a listing, or deploy publicly. Those steps wait for Kevin’s approval (and a public host, if a remote MCP URL is required).

## Daily collector

The collector reads `allowlist/sources.json`, fetches each URL with a polite delay (default 0.8s), stores raw bytes, a SHA-256 hash, a UTC timestamp, a normalized text form, and a unified diff when the hash changes.

Run by hand:

```bash
/workspace/specreceipt/scripts/run_snapshot.sh
```

Or from the project root: `python3 collector/collect.py`.

Suggested cron on this box (America/New_York), once a day, not more often — the official MCP Registry asks aggregators to sync infrequently (about hourly at most; daily is gentler):

```cron
15 4 * * * /usr/bin/python3 /workspace/specreceipt/collector/collect.py >> /workspace/specreceipt/data/logs/cron.log 2>&1
```

Do not raise concurrency against the official registry or APIs.guru. If a source starts returning 429 or a terms change, drop it from the allowlist the same day. Refresh the allowlist with `python3 collector/select_sources.py` only when we intentionally change coverage.

Logs land in `/workspace/specreceipt/data/logs/`. The catalog is `/workspace/specreceipt/data/catalog.sqlite`. Snapshots are under `/workspace/specreceipt/data/snapshots/`.

To serve the API and site on the box:

```bash
/workspace/specreceipt/scripts/serve.sh --host 127.0.0.1 --port 8787
```


## First snapshot (29 Nov 2026, America/New_York)

Two collector runs on this box, both polite 0.6s delay, User-Agent `SpecReceipt/0.1`:

1. 2:37 PM ET — first pass of 199 allowlist URLs: 97 ok, 88 not_found (mostly dead `apisetu.gov.in` official origin paths and a few stale civic URLs), 6 unreachable, 4 skipped for robots.txt (`api.weather.gov` and `api.reliefweb.int` are `Disallow: /`), 4 errors (size cap or bad URL). Failed official-origin attempts were kept in the SQLite catalog as historical receipts.
2. Allowlist regenerated to 187 sources: kept the 97 working URLs, fixed curated civic/gov paths, deduped official MCP Registry names across versions (90 unique latest manifests), and replaced dead origins with APIs.guru CC0 `swaggerUrl` copies. `collect.py --retry-failed` at 2:46 PM ET fetched the 90 missing sources: **90/90 ok**.

Current working corpus: **187/187 allowlist sources have an ok snapshot**. The database also retains 90 earlier failed source rows (277 sources, 289 snapshot rows total). Catalog is ~15 MB under `data/` (not a dist/build/out folder). No diffs yet — that is expected on day one.

Re-fetch only holes with `python3 collector/collect.py --retry-failed`. A full daily run should use `python3 collector/collect.py` (or `scripts/run_snapshot.sh`) so hash changes can store diffs.

## Hosting (free or cheap; do not deploy yet)

Netlify credits were exceeded earlier, so do **not** use Netlify as the default.

Options that work from this box or a free tier, once approved:

1. **Keep it on this box** (no new account). `scripts/serve.sh --host 127.0.0.1 --port 8787` is already enough for local MCP and HTTP tests. A tailscale/SSH tunnel can expose it privately. This is the right default until a domain exists.
2. **Cloudflare Pages** (free static hosting for `site/`). The HTTP API and collector still need a small compute host; Pages alone will not run the snapshotter or SQLite API.
3. **Fly.io or Render free/low tiers** — a single small VM can run `http_api.py` plus a daily cron for `collect.py`. Needs an account Kevin opens himself. Confirm the current free-tier limits on the vendor’s pricing page before signing up.
4. **GitHub Pages or Codeberg Pages** — fine for the static landing and docs only. Same split as Cloudflare Pages: the API needs somewhere else.
5. **A tiny VPS** (often a few dollars a month) if free compute tiers are too tight for daily fetches plus SQLite. Kevin would create and pay for this.

A public remote MCP URL (`streamable-http`) is required for some registry listings. The current MCP server is **stdio only**. Do not list a remote endpoint until one is hosted and approved. Do not put secrets in environment variables that this bot holds.

## MCP registry listings (do not submit yet)

### Official MCP Registry — registry.modelcontextprotocol.io

Official docs: [The MCP Registry](https://modelcontextprotocol.io/registry/about), publishing guide at `https://raw.githubusercontent.com/modelcontextprotocol/registry/refs/heads/main/docs/guides/publishing/publish-server.md`, and [server.json requirements](https://raw.githubusercontent.com/modelcontextprotocol/registry/main/docs/reference/server-json/official-registry-requirements.md).

Exact steps, after approval:

1. Decide a namespace. `io.github.<github-username>/specreceipt` uses GitHub login. A domain namespace (`com.example/specreceipt`) needs DNS or HTTP proof that Kevin controls the domain.
2. Install the publisher on a machine Kevin controls: `brew install mcp-publisher`, or a release binary from the official registry repo. Do not have this bot hold the publisher’s private key.
3. From the project: `mcp-publisher init` and edit `server.json`.
   - `$schema`: `https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json` (confirm the current schema URL at publish time).
   - `name`: the namespace from step 1.
   - `description`: **100 characters or fewer** (official limit; a 101-character description has been rejected).
   - For a local stdio server: a `packages` entry pointing at a **public** PyPI (or other supported) package Kevin publishes, plus stdio transport. For a hosted API: a `remotes` entry of type `streamable-http` and a public HTTPS URL. This MVP is stdio-only until hosting is approved.
4. Authenticate. GitHub: `mcp-publisher login github`. Domain: serve an Ed25519 public key as one line `v=MCPv1; k=ed25519; p=<base64>` at `https://<domain>/.well-known/mcp-registry-auth` (must be HTTP 200 with **no redirect**), then `mcp-publisher login http --domain <domain> --private-key <hex>`. Kevin keeps the private key.
5. `mcp-publisher publish` (or `mcp-publisher publish path/to/server.json`).
6. Verify: `curl "https://registry.modelcontextprotocol.io/v0.1/servers?search=specreceipt"` (search terms must be at least three characters).

Do not run steps 4–5 until Kevin has approved the listing text, the namespace, and (if needed) a public package or host.

### Glama — glama.ai/mcp/servers

Glama has said it ingests the official registry (Apideck, 31 Oct 2026; Advance Labs also reported remote servers appearing as connectors after a registry publish). After the official listing is live, check whether SpecReceipt already appears.

If it does not, use the **Add Server** control on [glama.ai/mcp/servers](https://glama.ai/mcp/servers). To later claim a GitHub-backed listing, Glama’s docs describe a `glama.json` at the repo root with maintainer GitHub usernames. Listing itself is described as free; boosted placement was advertised at $49/month — skip paid boosts unless Kevin asks. Do not submit before approval.

### Smithery — smithery.ai

As of 31 October 2026, Smithery’s hosted MCP proxy (`run.tools`, `server.smithery.ai`), accounts, API keys, and CLI were shut down. The site remains a public directory under Arcade.dev; verified pages are supposed to show the vendor’s own URL. A 4–13 Nov 2026 directory comparison found **no submission flow** on the homepage. Do not assume a CLI publish still works. Recheck smithery.ai at listing time; the practical path is: publish to the official registry first, then see whether the Arcade directory picked it up. Do not create a Smithery account “just in case.”

### PulseMCP — pulsemcp.com

As of checks in September–November 2026, PulseMCP **paused new submissions and listing changes** and said it would ingest the official MCP Registry when that pipeline is ready (one working-group member is on PulseMCP). Do not use an old submit form. Publish to the official registry, then watch PulseMCP after it reopens. Recheck the PulseMCP submit page before doing anything else.

## Stripe (Kevin only)

This MVP does **not** collect payment. Paid tiers are labeled coming soon on the site ($19 Builder, $49 Office, matching the plan). When Kevin is ready, and only he should do this:

1. Create a Stripe account in his name at stripe.com. Complete identity checks himself. This bot does not hold Stripe secret keys, restricted keys, or webhook secrets.
2. In the Stripe Dashboard, create a Product “SpecReceipt Builder” with a monthly recurring price of $19, and “SpecReceipt Office” at $49. Do not add a metered overage price until the API can actually meter.
3. Turn on Customer portal / billing so a customer can cancel.
4. If and when checkout is wired, use publishable keys in the browser and keep the secret key in a secret store only Kevin can access — not in this repo, not in a bot wallet, not in a chat log.
5. Do not enable x402 or any wallet the bot would hold. If crypto is added later, Kevin holds the wallet.

No Stripe objects should be created by this bot.

## Kill or pause rules

- A source’s terms or robots.txt forbid fetching: drop it the same day.
- The work turns into an alerting dashboard: stop and revisit the plan.
- Before any public listing or deploy: stop and get approval.
