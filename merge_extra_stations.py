#!/usr/bin/env python3
import json
import os
import re
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlparse

STATIONS_FILE = "stations.json"
EXTRA_FILE = "extra_stations.json"
ALLOWED_CDN_HOSTS = {
    "radio.wavespb.com",
    "d3r9rhourdc02u.cloudfront.net",
}
RB_SERVERS = [
    "https://de1.api.radio-browser.info",
    "https://fi1.api.radio-browser.info",
    "https://all.api.radio-browser.info",
]
AIR_KEYWORDS = ("akashvani", "all india radio", "vividh bharati", "fm gold", "fm rainbow", "raagam", "air ")


def norm_url(url: str) -> str:
    return (url or "").strip().rstrip("/")


def norm_name(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (name or "").lower())).strip()


def is_modern_pb_cdn(url: str) -> bool:
    try:
        p = urlparse(url)
        return p.scheme in ("http", "https") and (p.hostname or "").lower() in ALLOWED_CDN_HOSTS
    except Exception:
        return False


def is_legacy_bitgravity(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return host == "bitgravity.com" or host.endswith(".bitgravity.com")
    except Exception:
        return "bitgravity.com" in (url or "").lower()


def fetch_radiobrowser_air() -> list:
    headers = {"User-Agent": "WebRadioOS-AkashvaniMerger/2.1"}
    queries = [
        "/json/stations/search?countrycode=IN&name=akashvani&hidebroken=true&limit=500",
        "/json/stations/search?countrycode=IN&name=all%20india%20radio&hidebroken=true&limit=500",
        "/json/stations/search?countrycode=IN&name=air&hidebroken=true&limit=500",
        "/json/stations/search?countrycode=IN&name=vividh%20bharati&hidebroken=true&limit=200",
    ]
    found = []
    seen_rb_urls = set()
    for q in queries:
        for base in RB_SERVERS:
            try:
                req = urllib.request.Request(base + q, headers=headers)
                with urllib.request.urlopen(req, timeout=12) as resp:
                    if resp.status != 200:
                        continue
                    rows = json.loads(resp.read().decode("utf-8", errors="replace"))
                    if not isinstance(rows, list):
                        continue
                    for r in rows:
                        u = norm_url(r.get("url_resolved") or r.get("url") or "")
                        nm = (r.get("name") or "").strip()
                        if not u or not nm or u in seen_rb_urls:
                            continue
                        if not is_modern_pb_cdn(u):
                            continue
                        low_nm = nm.lower()
                        if not any(k in low_nm for k in AIR_KEYWORDS):
                            continue
                        seen_rb_urls.add(u)
                        found.append({
                            "name": nm,
                            "stream_url": u,
                            "state": (r.get("state") or "NATIONAL").strip().upper() or "NATIONAL",
                            "language": (r.get("language") or "Hindi").strip().title() or "Hindi",
                            "epg_url": "",
                            "epg_id": "",
                        })
                    break
            except Exception:
                continue
    return found


def main() -> None:
    if not os.path.exists(STATIONS_FILE):
        raise SystemExit(f"{STATIONS_FILE} not found; run scrape_radio.py first.")

    with open(STATIONS_FILE, "r", encoding="utf-8") as f:
        raw_stations = json.load(f)

    if not isinstance(raw_stations, list) or len(raw_stations) < 50:
        raise SystemExit(f"Invalid base station count ({len(raw_stations)}); aborting merge.")

    modern_names = {
        norm_name(s.get("name", ""))
        for s in raw_stations
        if is_modern_pb_cdn(s.get("stream_url", ""))
    }
    stations = [
        s for s in raw_stations
        if not (is_legacy_bitgravity(s.get("stream_url", "")) and norm_name(s.get("name", "")) in modern_names)
    ]

    base_count = len(stations)
    seen_urls = {norm_url(s.get("stream_url", "")) for s in stations if s.get("stream_url")}
    idx_by_name = {norm_name(s.get("name", "")): i for i, s in enumerate(stations)}

    extra_added = 0
    extra_upgraded = 0
    extra_yielded = 0
    if os.path.exists(EXTRA_FILE):
        with open(EXTRA_FILE, "r", encoding="utf-8") as f:
            extras = json.load(f)
        if isinstance(extras, list):
            for item in extras:
                nm = (item.get("name") or "").strip()
                u = norm_url(item.get("stream_url") or "")
                if not nm or not u:
                    continue
                nn = norm_name(nm)
                if (item.get("override") or item.get("force_override")) and nn in idx_by_name:
                    old_u = norm_url(stations[idx_by_name[nn]].get("stream_url", ""))
                    if item.get("force_override") or is_legacy_bitgravity(old_u):
                        if old_u != u:
                            stations[idx_by_name[nn]]["stream_url"] = u
                            seen_urls.add(u)
                            extra_upgraded += 1
                    else:
                        extra_yielded += 1
                        print(f"[YIELD] {nm}: live.php already upgraded to {old_u}")
                    continue
                if u in seen_urls or nn in idx_by_name:
                    continue
                stations.append({
                    "name": nm,
                    "stream_url": u,
                    "state": (item.get("state") or "NATIONAL").strip().upper(),
                    "language": (item.get("language") or "Hindi").strip(),
                    "epg_url": (item.get("epg_url") or "").strip(),
                    "epg_id": str(item.get("epg_id") or ""),
                })
                seen_urls.add(u)
                idx_by_name[nn] = len(stations) - 1
                extra_added += 1

    rb_added = 0
    try:
        rb_candidates = fetch_radiobrowser_air()
        for item in rb_candidates:
            u = norm_url(item["stream_url"])
            nn = norm_name(item["name"])
            if u in seen_urls or nn in idx_by_name:
                continue
            stations.append(item)
            seen_urls.add(u)
            idx_by_name[nn] = len(stations) - 1
            rb_added += 1
    except Exception as exc:
        print(f"[WARN] RadioBrowser enrichment skipped: {exc}")

    if stations:
        stations[0]["last_checked_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    with open(STATIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(stations, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(
        f"[OK] Merged stations.json: base={base_count}, extra_added={extra_added}, "
        f"extra_upgraded={extra_upgraded}, extra_yielded={extra_yielded}, "
        f"rb_cdn_added={rb_added}, total={len(stations)}"
    )


if __name__ == "__main__":
    main()
