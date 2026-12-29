#!/usr/bin/env python3
import argparse
import json
import os
import re
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlparse, urlunparse

SCRAPED_FILE = "_scraped_stations.json"
STATIONS_FILE = "stations.json"
EXTRA_FILE = "extra_stations.json"
README_FILE = "README.md"

MIN_TOTAL_STATIONS = 200
MAX_DROP_RATIO = 0.15

ALLOWED_CDN_HOSTS = {
    "radio.wavespb.com",
    "d3r9rhourdc02u.cloudfront.net",
}
RB_SERVERS = [
    "https://de1.api.radio-browser.info",
    "https://fi1.api.radio-browser.info",
    "https://all.api.radio-browser.info",
]
AIR_RE = re.compile(
    r"(?:^air\b|\b(?:akashvani|all india radio|vividh bharati|fm gold|fm rainbow|raagam)\b)",
    re.I,
)


def norm_url(url: str) -> str:
    raw = (url or "").strip().rstrip("/")
    if not raw:
        return ""
    try:
        p = urlparse(raw)
        if p.scheme.lower() not in ("http", "https") or not p.netloc:
            return raw
        return urlunparse((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), p.params, p.query, ""))
    except Exception:
        return raw


def norm_name(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (name or "").lower())).strip()


def canon_air_name(name: str) -> str:
    nn = norm_name(name)
    return re.sub(r"^(all india radio|air)\s+", "akashvani ", nn)


def is_modern_pb_cdn(url: str) -> bool:
    try:
        p = urlparse(url)
        return p.scheme.lower() in ("http", "https") and (p.hostname or "").lower() in ALLOWED_CDN_HOSTS
    except Exception:
        return False


def is_legacy_bitgravity(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return host == "bitgravity.com" or host.endswith(".bitgravity.com")
    except Exception:
        return "bitgravity.com" in (url or "").lower()


def strip_meta(stations: list) -> list:
    return [
        {k: v for k, v in s.items() if k != "last_checked_utc"}
        for s in stations
        if isinstance(s, dict)
    ]


def fetch_radiobrowser_air() -> list:
    headers = {"User-Agent": "WebRadioOS-AkashvaniMerger/2.3"}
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
                        if not AIR_RE.search(nm):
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


def md_escape(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def write_readme(stations: list, timestamp_utc: str) -> None:
    hosts = Counter((urlparse(s.get("stream_url", "")).hostname or "unknown").lower() for s in stations)
    host_summary = ", ".join(f"`{h}`: {c}" for h, c in hosts.most_common())
    lines = [
        "# Akashvani (All India Radio) Live Stations",
        "",
        "Automated daily mirror of All India Radio live stream URLs from [Akashvani](https://akashvani.gov.in/radio/live.php) for WebRadio OS.",
        "",
        f"*Last updated: {timestamp_utc} — {len(stations)} stations ({host_summary})*",
        "",
        "| Channel Name | Stream URL | State | Language | Programme Guide |",
        "| --- | --- | --- | --- | --- |",
    ]
    for s in stations:
        epg = f"[EPG]({s['epg_url']})" if s.get("epg_url") else ""
        lines.append(
            f"| {md_escape(s.get('name', ''))} | [Stream]({s.get('stream_url', '')}) | "
            f"{md_escape(s.get('state', ''))} | {md_escape(s.get('language', ''))} | {epg} |"
        )
    lines.append("")
    with open(README_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))


def write_step_summary(stations: list, prev_stations: list, stats: dict, changed: bool) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    hosts = Counter((urlparse(s.get("stream_url", "")).hostname or "unknown").lower() for s in stations)
    bg_list = [s["name"] for s in stations if is_legacy_bitgravity(s.get("stream_url", ""))]

    prev_map = {canon_air_name(s.get("name", "")): s for s in prev_stations}
    curr_map = {canon_air_name(s.get("name", "")): s for s in stations}
    added = [curr_map[k]["name"] for k in sorted(set(curr_map) - set(prev_map))]
    removed = [prev_map[k]["name"] for k in sorted(set(prev_map) - set(curr_map))]
    url_changed = [
        curr_map[k]["name"]
        for k in sorted(set(curr_map) & set(prev_map))
        if norm_url(curr_map[k].get("stream_url", "")) != norm_url(prev_map[k].get("stream_url", ""))
    ]

    lines = [
        "### Akashvani Station Sync Summary",
        "",
        f"- **Status:** {'Updated' if changed else 'No changes detected'}",
        f"- **Total stations:** {len(stations)} (base={stats['base']}, extra_added={stats['extra_added']}, "
        f"extra_upgraded={stats['extra_upgraded']}, rb_added={stats['rb_added']}, "
        f"rb_upgraded={stats['rb_upgraded']}, retained_prev={stats['retained_prev']})",
        "- **CDN hosts:** " + ", ".join(f"`{h}` ({c})" for h, c in hosts.most_common()),
        f"- **Remaining bitgravity ({len(bg_list)}):** {', '.join(bg_list) if bg_list else 'None'}",
        f"- **Diff vs previous:** +{len(added)} added, -{len(removed)} removed, ~{len(url_changed)} URLs changed",
        "",
    ]
    if stats["unknown_hosts"]:
        lines.append(f"- **New/unknown CDN hosts detected:** {', '.join(sorted(stats['unknown_hosts']))}")
    if added:
        lines.append(f"- **Added:** {', '.join(added[:20])}")
    if removed:
        lines.append(f"- **Removed:** {', '.join(removed[:20])}")
    if url_changed:
        lines.append(f"- **URL changed:** {', '.join(url_changed[:20])}")
    lines.append("")

    with open(summary_path, "a", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="Rewrite stations.json and README.md even if unchanged")
    args = ap.parse_args()

    src_path = SCRAPED_FILE if os.path.exists(SCRAPED_FILE) else STATIONS_FILE
    if not os.path.exists(src_path):
        raise SystemExit(f"{src_path} not found; run scrape_radio.py first.")

    with open(src_path, "r", encoding="utf-8") as f:
        raw_stations = json.load(f)

    if not isinstance(raw_stations, list) or len(raw_stations) < 150:
        raise SystemExit(f"Invalid base station count ({len(raw_stations)}); aborting merge.")

    prev_stations = []
    if os.path.exists(STATIONS_FILE):
        with open(STATIONS_FILE, "r", encoding="utf-8") as f:
            loaded_prev = json.load(f)
            if isinstance(loaded_prev, list):
                prev_stations = loaded_prev

    modern_names = {
        canon_air_name(s.get("name", ""))
        for s in raw_stations
        if is_modern_pb_cdn(s.get("stream_url", ""))
    }
    stations = []
    seen_name_url = set()
    seen_urls = set()
    idx_by_canon = {}

    # Keep all distinct live.php channels (even if two named channels share a relay URL);
    # only skip exact (name, url) duplicates or legacy bitgravity copies of an already-modern name.
    for s in raw_stations:
        u = norm_url(s.get("stream_url", ""))
        nm = (s.get("name") or "").strip()
        if not nm or not u:
            continue
        cn = canon_air_name(nm)
        if is_legacy_bitgravity(u) and cn in modern_names:
            continue
        if (cn, u) in seen_name_url:
            continue
        stations.append({
            "name": nm,
            "stream_url": u,
            "state": (s.get("state") or "NATIONAL").strip(),
            "language": (s.get("language") or "Hindi").strip(),
            "epg_url": (s.get("epg_url") or "").strip(),
            "epg_id": str(s.get("epg_id") or ""),
        })
        seen_name_url.add((cn, u))
        seen_urls.add(u)
        idx_by_canon.setdefault(cn, len(stations) - 1)

    base_count = len(stations)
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
                cn = canon_air_name(nm)
                if (item.get("override") or item.get("force_override")) and cn in idx_by_canon:
                    old_u = norm_url(stations[idx_by_canon[cn]].get("stream_url", ""))
                    if item.get("force_override") or is_legacy_bitgravity(old_u):
                        if old_u != u:
                            stations[idx_by_canon[cn]]["stream_url"] = u
                            seen_urls.add(u)
                            extra_upgraded += 1
                    else:
                        extra_yielded += 1
                        print(f"[YIELD] {nm}: live.php already upgraded to {old_u}")
                    continue
                if cn in idx_by_canon or u in seen_urls:
                    continue
                stations.append({
                    "name": nm,
                    "stream_url": u,
                    "state": (item.get("state") or "NATIONAL").strip().upper(),
                    "language": (item.get("language") or "Hindi").strip(),
                    "epg_url": (item.get("epg_url") or "").strip(),
                    "epg_id": str(item.get("epg_id") or ""),
                })
                seen_name_url.add((cn, u))
                seen_urls.add(u)
                idx_by_canon[cn] = len(stations) - 1
                extra_added += 1

    rb_added = 0
    rb_upgraded = 0
    try:
        rb_candidates = fetch_radiobrowser_air()
        for item in rb_candidates:
            u = norm_url(item["stream_url"])
            cn = canon_air_name(item["name"])
            if cn in idx_by_canon:
                existing = stations[idx_by_canon[cn]]
                if is_legacy_bitgravity(existing.get("stream_url", "")) and is_modern_pb_cdn(u):
                    print(f"[UPGRADE-RB] {existing['name']}: {existing['stream_url']} -> {u}")
                    existing["stream_url"] = u
                    seen_urls.add(u)
                    rb_upgraded += 1
                continue
            if u in seen_urls:
                continue
            stations.append(item)
            seen_name_url.add((cn, u))
            seen_urls.add(u)
            idx_by_canon[cn] = len(stations) - 1
            rb_added += 1
    except Exception as exc:
        print(f"[WARN] RadioBrowser enrichment skipped: {exc}")

    # Zero-deletion retention: never drop a previously known station just because
    # it is temporarily off-air or unlisted during a time-based broadcast window.
    retained_prev = 0
    for prev in prev_stations:
        if not isinstance(prev, dict):
            continue
        nm = (prev.get("name") or "").strip()
        u = norm_url(prev.get("stream_url") or "")
        if not nm or not u:
            continue
        cn = canon_air_name(nm)
        if cn in idx_by_canon:
            continue
        if is_legacy_bitgravity(u) and cn in modern_names:
            continue
        stations.append({
            "name": nm,
            "stream_url": u,
            "state": (prev.get("state") or "NATIONAL").strip(),
            "language": (prev.get("language") or "Hindi").strip(),
            "epg_url": (prev.get("epg_url") or "").strip(),
            "epg_id": str(prev.get("epg_id") or ""),
        })
        seen_name_url.add((cn, u))
        seen_urls.add(u)
        idx_by_canon[cn] = len(stations) - 1
        retained_prev += 1
        print(f"[RETAIN] Preserved temporarily unlisted/off-air station: {nm}")

    if len(stations) < MIN_TOTAL_STATIONS:
        raise SystemExit(f"Merged count {len(stations)} < {MIN_TOTAL_STATIONS}; aborting write.")
    if len(prev_stations) >= MIN_TOTAL_STATIONS:
        min_allowed = int(len(prev_stations) * (1.0 - MAX_DROP_RATIO))
        if len(stations) < min_allowed:
            raise SystemExit(
                f"Merged count dropped too steeply ({len(stations)} vs previous {len(prev_stations)}); aborting write."
            )

    unknown_hosts = set()
    for s in stations:
        host = (urlparse(s["stream_url"]).hostname or "").lower()
        if host and host not in ALLOWED_CDN_HOSTS and not is_legacy_bitgravity(s["stream_url"]):
            unknown_hosts.add(host)
    if unknown_hosts:
        print(f"[NOTICE] New/unknown CDN hosts detected: {sorted(unknown_hosts)}")

    changed = args.force or (not os.path.exists(README_FILE)) or (strip_meta(stations) != strip_meta(prev_stations))
    stats = {
        "base": base_count,
        "extra_added": extra_added,
        "extra_upgraded": extra_upgraded,
        "extra_yielded": extra_yielded,
        "rb_added": rb_added,
        "rb_upgraded": rb_upgraded,
        "retained_prev": retained_prev,
        "unknown_hosts": unknown_hosts,
    }

    if changed:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        if stations:
            stations[0]["last_checked_utc"] = ts
        with open(STATIONS_FILE, "w", encoding="utf-8", newline="\n") as f:
            json.dump(stations, f, indent=2, ensure_ascii=False)
            f.write("\n")
        write_readme(stations, ts)
        print(
            f"[OK] Updated stations.json & README.md: base={base_count}, extra_added={extra_added}, "
            f"extra_upgraded={extra_upgraded}, extra_yielded={extra_yielded}, "
            f"rb_added={rb_added}, rb_upgraded={rb_upgraded}, retained_prev={retained_prev}, total={len(stations)}"
        )
    else:
        print(
            f"[OK] No station changes detected (total={len(stations)}); "
            "keeping existing stations.json & README.md unchanged."
        )

    write_step_summary(stations, prev_stations, stats, changed)

    if os.path.exists(SCRAPED_FILE):
        os.remove(SCRAPED_FILE)


if __name__ == "__main__":
    main()
