"""Build a 100–200 source allowlist from public, ToS-friendly directories."""

from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "allowlist" / "sources.json"
DB_PATH = ROOT / "data" / "catalog.sqlite"
UA = "SpecReceipt/0.1 (+local corpus; polite daily snapshots of public specs)"

HEAD_PROVIDERS = {
    "googleapis.com",
    "google.com",
    "azure.com",
    "windows.net",
    "amazonaws.com",
    "microsoft.com",
    "facebook.com",
    "meta.com",
    "apple.com",
    "oracle.com",
    "ibm.com",
    "salesforce.com",
    "twilio.com",
    "stripe.com",
    "github.com",
    "gitlab.com",
    "cloudflare.com",
    "atlassian.com",
    "azure-apim.net",
}

# Official-origin files from these hosts 404'd, timed out, broke TLS, or
# were over the snapshot size cap on 2026-11-29. Use other sources instead.
SKIP_PROVIDERS = {
    "apisetu.gov.in",
    "amentum.space",
    "citycontext.com",
    "esgenterprise.com",
    "unicourt.com",
    "weber-gesamtausgabe.de",
    "europeana.eu",
    "osf.io",
    "dnd5eapi.co",
    "monarchinitiative.org",
    "illumidesk.com",
    "optimade.local",
}


def get_json(url: str, timeout: int = 60) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def curated() -> list[dict]:
    """Hand-picked public official specs and machine-readable catalogs."""
    items = [
        {
            "id": "gov-weather-nws-openapi",
            "url": "https://www.weather.gov/documentation/services-web-api",
            "kind": "docs",
            "title": "US National Weather Service API documentation",
            "notes": (
                "api.weather.gov/robots.txt is 'User-agent: * / Disallow: /', so the "
                "official OpenAPI file is not fetched. Snapshot is the public documentation page."
            ),
            "official_source": "https://www.weather.gov/documentation/services-web-api",
        },
        {
            "id": "gov-openfda-openapi",
            "url": "https://api.fda.gov/drug/label.json?limit=1",
            "kind": "docs",
            "title": "OpenFDA drug-label API probe",
            "notes": (
                "api.fda.gov/openapi.json returned 404 on 2026-11-29. This official "
                "JSON probe includes the living meta contract and disclaimer."
            ),
            "official_source": "https://open.fda.gov/apis/",
        },
        {
            "id": "gov-census-data-catalog",
            "url": "https://api.census.gov/data/2023/acs/acs1.json",
            "kind": "docs",
            "title": "US Census ACS 2023 1-year dataset metadata",
            "notes": "Full api.census.gov/data.json exceeded the 1.5MB snapshot cap; this official dataset catalog is a bounded stand-in.",
            "official_source": "https://www.census.gov/data/developers.html",
        },
        {
            "id": "gov-data-gov-ckan-status",
            "url": "https://api.data.gov/",
            "kind": "docs",
            "title": "api.data.gov developer portal",
            "notes": "catalog.data.gov CKAN status_show returned 404 on 2026-11-29. Snapshot is the official API portal page.",
            "official_source": "https://api.data.gov/",
        },
        {
            "id": "gov-usaspending-docs",
            "url": "https://api.usaspending.gov/api/v2/references/toptier_agencies/",
            "kind": "docs",
            "title": "USAspending.gov toptier agencies (JSON)",
            "notes": "Official OpenAPI docs path returned 404; this public JSON index is a living contract probe.",
            "official_source": "https://api.usaspending.gov/docs/",
        },
        {
            "id": "gov-federalregister-api",
            "url": "https://www.federalregister.gov/api/v1/agencies.json",
            "kind": "docs",
            "title": "Federal Register agencies index (JSON)",
            "notes": "Public official JSON index; used as a living civic contract probe.",
            "official_source": "https://www.federalregister.gov/developers/documentation/api/v1",
        },
        {
            "id": "gov-usgs-earthquake-version",
            "url": "https://earthquake.usgs.gov/fdsnws/event/1/version",
            "kind": "docs",
            "title": "USGS FDSN event API version",
            "notes": "Public official version probe for a long-lived geoscience API.",
            "official_source": "https://earthquake.usgs.gov/fdsnws/event/1/",
        },
        {
            "id": "gov-usgs-fdsn-application-json",
            "url": "https://earthquake.usgs.gov/fdsnws/event/1/application.json",
            "kind": "docs",
            "title": "USGS FDSN event application metadata",
            "notes": "Public official machine-readable application description.",
            "official_source": "https://earthquake.usgs.gov/fdsnws/event/1/",
        },
        {
            "id": "gov-reliefweb-reports-openapi-probe",
            "url": "https://apidoc.reliefweb.int/",
            "kind": "docs",
            "title": "UN OCHA ReliefWeb API documentation",
            "notes": "api.reliefweb.int/robots.txt disallows all paths; snapshot is the official public API docs site.",
            "official_source": "https://apidoc.reliefweb.int/",
        },
        {
            "id": "gov-worldbank-sources",
            "url": "https://api.worldbank.org/v2/sources?format=json&per_page=20",
            "kind": "docs",
            "title": "World Bank API sources",
            "notes": "Public official JSON catalog.",
            "official_source": "https://datahelpdesk.worldbank.org/knowledgebase/articles/889392",
        },
        {
            "id": "civic-tampa-catalog",
            "url": "https://data.cityoforlando.net/api/catalog/v1?limit=1",
            "kind": "docs",
            "title": "City of Orlando open-data catalog (Socrata)",
            "notes": "data.tampagov.net catalog returned 404 on 2026-11-29; replaced with a working Florida civic catalog probe.",
            "official_source": "https://data.cityoforlando.net/",
        },
        {
            "id": "civic-stpete-catalog",
            "url": "https://data.sfgov.org/api/catalog/v1?limit=1",
            "kind": "docs",
            "title": "San Francisco open-data catalog (Socrata)",
            "notes": "opendata.stpete.org failed TLS (UNEXPECTED_EOF) on 2026-11-29; replaced with a working civic catalog probe.",
            "official_source": "https://data.sfgov.org/",
        },
        {
            "id": "civic-chicago-catalog",
            "url": "https://data.cityofchicago.org/api/catalog/v1?limit=1",
            "kind": "docs",
            "title": "City of Chicago open-data catalog (Socrata)",
            "notes": "Public civic catalog probe, limit=1 to stay under the snapshot size cap.",
            "official_source": "https://data.cityofchicago.org/",
        },
        {
            "id": "civic-nola-catalog",
            "url": "https://data.nola.gov/api/catalog/v1?limit=1",
            "kind": "docs",
            "title": "City of New Orleans open-data catalog (Socrata)",
            "notes": "Public civic catalog probe, limit=1.",
            "official_source": "https://data.nola.gov/",
        },
        {
            "id": "meta-mcp-registry-openapi",
            "url": "https://registry.modelcontextprotocol.io/openapi.yaml",
            "kind": "openapi",
            "title": "Official MCP Registry OpenAPI",
            "notes": "Public official OpenAPI for the MCP registry aggregator API.",
            "official_source": "https://registry.modelcontextprotocol.io/docs",
        },
        {
            "id": "meta-apis-guru-openapi",
            "url": "https://api.apis.guru/v2/openapi.yaml",
            "kind": "openapi",
            "title": "APIs.guru directory OpenAPI",
            "notes": "CC0 directory API used to discover public specs.",
            "official_source": "https://apis.guru/api-doc",
        },
        {
            "id": "meta-mcp-server-schema",
            "url": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
            "kind": "docs",
            "title": "Official MCP server.json JSON Schema (2025-12-11)",
            "notes": "Public schema used by registry entries.",
            "official_source": "https://modelcontextprotocol.io/registry/about",
        },
    ]
    return items


def _skip_provider(key: str, provider: str) -> bool:
    if any(provider == h or provider.endswith("." + h) or key.startswith(h) for h in HEAD_PROVIDERS):
        return True
    if any(provider == h or provider.endswith("." + h) or key.startswith(h) or h in key for h in SKIP_PROVIDERS):
        return True
    return False


def from_apis_guru(limit: int = 110) -> list[dict]:
    listing = get_json("https://api.apis.guru/v2/list.json")
    candidates = []
    for key, entry in listing.items():
        provider = key.split(":")[0]
        if _skip_provider(key, provider):
            continue
        preferred = entry.get("preferred")
        versions = entry.get("versions") or {}
        ver = versions.get(preferred) or (next(iter(versions.values())) if versions else None)
        if not ver:
            continue
        info = ver.get("info") or {}
        cats = info.get("x-apisguru-categories") or []
        origins = info.get("x-origin") or []
        origin_url = None
        if origins and isinstance(origins, list):
            origin_url = (origins[0] or {}).get("url")
        # Always use the CC0 APIs.guru-hosted copy. Many "official" origin
        # URLs in the directory are stale (404) even when they look like specs.
        swagger = ver.get("swaggerUrl")
        if not swagger or not swagger.startswith("https://"):
            continue
        if any(ch.isspace() for ch in swagger):
            continue
        prefer = 0
        if "open_data" in cats:
            prefer += 5
        if any(c in cats for c in ("transport", "location", "financial", "ecommerce", "iot")):
            prefer += 2
        if (ver.get("updated") or "") >= "2022":
            prefer += 2
        candidates.append(
            (
                prefer,
                ver.get("updated") or "",
                {
                    "id": "openapi-" + re.sub(r"[^a-zA-Z0-9._-]+", "-", key),
                    "url": swagger,
                    "kind": "openapi",
                    "title": info.get("title") or key,
                    "notes": f"APIs.guru CC0 copy of {key}; categories={cats}; preferred={preferred}",
                    "official_source": origin_url or swagger,
                },
            )
        )
    candidates.sort(key=lambda x: (-x[0], x[1], x[2]["id"]))
    seen = set()
    out = []
    for _p, _u, src in candidates:
        if src["url"] in seen:
            continue
        seen.add(src["url"])
        out.append(src)
        if len(out) >= limit:
            break
    return out


def from_mcp_registry(limit: int = 80, page_size: int = 100) -> list[dict]:
    """Unique latest-version registry documents. The list API repeats names across versions."""
    out = []
    seen_names: set[str] = set()
    cursor = None
    pages = 0
    while len(out) < limit and pages < 8:
        url = f"https://registry.modelcontextprotocol.io/v0.1/servers?limit={page_size}"
        if cursor:
            url += f"&cursor={urllib.parse.quote(cursor)}"
        payload = get_json(url)
        pages += 1
        batch = payload.get("servers") or []
        if not batch:
            break
        for item in batch:
            server = item.get("server") or {}
            name = server.get("name")
            if not name or name in seen_names:
                continue
            seen_names.add(name)
            encoded = urllib.parse.quote(name, safe="")
            detail_url = (
                f"https://registry.modelcontextprotocol.io/v0.1/servers/{encoded}/versions/latest"
            )
            sid = "mcp-" + re.sub(r"[^a-zA-Z0-9._-]+", "-", name)
            out.append(
                {
                    "id": sid,
                    "url": detail_url,
                    "kind": "mcp_manifest",
                    "title": server.get("title") or name,
                    "notes": (server.get("description") or "")[:300],
                    "official_source": server.get("websiteUrl")
                    or ((server.get("remotes") or [{}])[0].get("url") if server.get("remotes") else None),
                }
            )
            if len(out) >= limit:
                break
        cursor = (payload.get("metadata") or {}).get("nextCursor")
        if not cursor:
            break
        time.sleep(0.4)
    return out


def _ok_source_ids() -> set[str]:
    if not DB_PATH.exists():
        return set()
    con = sqlite3.connect(DB_PATH)
    try:
        rows = con.execute(
            "SELECT DISTINCT source_id FROM snapshots WHERE status = 'ok'"
        ).fetchall()
        return {r[0] for r in rows}
    finally:
        con.close()


def main() -> None:
    existing: list[dict] = []
    if OUT.exists():
        payload = json.loads(OUT.read_text(encoding="utf-8"))
        existing = payload.get("sources") or []

    ok_ids = _ok_source_ids()
    sources: list[dict] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()

    def add_all(batch: list[dict], replace: bool = False) -> None:
        for src in batch:
            if src["id"] in seen_ids:
                if replace:
                    sources[:] = [s for s in sources if s["id"] != src["id"]]
                    seen_ids.discard(src["id"])
                    # url may have changed; allow the new url
                else:
                    continue
            if src["url"] in seen_urls and src["id"] not in ok_ids:
                continue
            seen_ids.add(src["id"])
            seen_urls.add(src["url"])
            sources.append(src)

    # Keep sources that already have a successful snapshot, unless a curated
    # entry below intentionally updates the same id (dead official URL, etc.).
    add_all([s for s in existing if s.get("id") in ok_ids])
    print(f"kept ok {len(sources)}")

    curated_items = curated()
    curated_ids = {s["id"] for s in curated_items}
    add_all(curated_items, replace=True)
    print(f"after curated {len(sources)}")

    add_all(from_mcp_registry(limit=90))
    print(f"after mcp {len(sources)}")
    remaining = 200 - len(sources)
    add_all(from_apis_guru(limit=max(remaining, 80)))
    print(f"after guru {len(sources)}")
    if len(sources) > 200:
        # Never drop a curated or already-ok source when trimming.
        protected = ok_ids | curated_ids
        kept = [s for s in sources if s["id"] in protected]
        extra = [s for s in sources if s["id"] not in protected]
        sources = (kept + extra)[:200]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "count": len(sources),
                "sources": sources,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    kinds: dict[str, int] = {}
    for s in sources:
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
    print(f"wrote {OUT} count={len(sources)} kinds={kinds}")


if __name__ == "__main__":
    main()
