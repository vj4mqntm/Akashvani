#!/usr/bin/env python3
import html
import json
import re
import ssl
import urllib.request
from datetime import datetime, timezone

LIVE_URL = "https://akashvani.gov.in/radio/live.php"
STATIONS_FILE = "stations.json"
README_FILE = "README.md"


def strip_js_comments(js_text: str) -> str:
    """Remove // and /* */ JS comments while preserving 'https://' inside quotes."""
    out = []
    i = 0
    n = len(js_text)
    in_sq = False
    in_dq = False
    while i < n:
        ch = js_text[i]
        nxt = js_text[i + 1] if i + 1 < n else ""
        if in_sq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_sq = False
            i += 1
        elif in_dq:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_dq = False
            i += 1
        else:
            if ch == "'":
                in_sq = True
                out.append(ch)
                i += 1
            elif ch == '"':
                in_dq = True
                out.append(ch)
                i += 1
            elif ch == "/" and nxt == "/":
                i += 2
                while i < n and js_text[i] != "\n":
                    i += 1
            elif ch == "/" and nxt == "*":
                i += 2
                while i + 1 < n and not (js_text[i] == "*" and js_text[i + 1] == "/"):
                    i += 1
                i += 2
            else:
                out.append(ch)
                i += 1
    return "".join(out)


def clean_text(raw: str) -> str:
    s = re.sub(r"<[^>]+>", " ", raw or "")
    s = html.unescape(s).replace("\u200b", "")
    return re.sub(r"\s+", " ", s).strip()


def fetch_html(url: str) -> str:
    ctx = ssl._create_unverified_context()
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "text/html,*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=25, context=ctx) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_channels_js(page_html: str) -> dict:
    m = re.search(r"var\s+channels\s*=\s*\{", page_html)
    if not m:
        raise RuntimeError("Could not find 'var channels = {' in live.php")
    js_clean = strip_js_comments(page_html[m.start():])
    entry_re = re.compile(r"['\"](\d+)['\"]\s*:\s*\{([^}]*)\}", re.S)
    url_re = re.compile(r"\blive_url\s*:\s*['\"]([^'\"]+)['\"]")
    name_re = re.compile(r"\bname\s*:\s*['\"]([^'\"]+)['\"]")

    channels = {}
    for cid, body in entry_re.findall(js_clean):
        um = url_re.search(body)
        if not um:
            continue
        url = um.group(1).strip()
        if not url.startswith(("http://", "https://")):
            continue
        nm = name_re.search(body)
        channels[cid] = {
            "stream_url": url,
            "js_name": clean_text(nm.group(1)) if nm else "",
        }
    return channels


def parse_stations(page_html: str) -> list:
    ch_map = parse_channels_js(page_html)
    li_re = re.compile(
        r'<li\b[^>]*class="[^"]*selectchannel[^"]*"[^>]*data-channel="(\d+)"[^>]*>(.*?)</li>',
        re.S | re.I,
    )

    raw_items = []
    search_name_counts = {}
    for cid, inner in li_re.findall(page_html):
        if cid not in ch_map:
            continue
        vis_m = re.search(r'<div\s+class="channel-name"[^>]*>(.*?)</div>', inner, re.S | re.I)
        srch_m = re.search(r'<p\s+class="channel-name"[^>]*>(.*?)</p>', inner, re.S | re.I)
        st_m = re.search(r'<p\s+class="channel-state"[^>]*>(.*?)</p>', inner, re.S | re.I)
        lg_m = re.search(r'<p\s+class="channel-language"[^>]*>(.*?)</p>', inner, re.S | re.I)
        epg_m = re.search(r'href="([^"]*)"[^>]*class="epg-button"|class="epg-button"[^>]*href="([^"]*)"', inner, re.S | re.I)

        vis_name = clean_text(vis_m.group(1)) if vis_m else ""
        srch_name = clean_text(srch_m.group(1)) if srch_m else ""
        state = clean_text(st_m.group(1)) if st_m else "NATIONAL"
        lang = clean_text(lg_m.group(1)) if lg_m else "Hindi"
        epg_url = ""
        if epg_m:
            raw_epg = (epg_m.group(1) or epg_m.group(2) or "").strip()
            if raw_epg.startswith(("http://", "https://")) and not raw_epg.endswith("/#"):
                epg_url = raw_epg

        key = srch_name.lower()
        if key:
            search_name_counts[key] = search_name_counts.get(key, 0) + 1

        raw_items.append((cid, vis_name, srch_name, state, lang, epg_url))

    stations = []
    for cid, vis_name, srch_name, state, lang, epg_url in raw_items:
        if srch_name and search_name_counts.get(srch_name.lower(), 0) > 1 and vis_name and vis_name.lower() != srch_name.lower():
            name = vis_name
        else:
            name = srch_name or vis_name or ch_map[cid]["js_name"] or f"Akashvani {cid}"

        stations.append({
            "name": name,
            "stream_url": ch_map[cid]["stream_url"],
            "state": state,
            "language": lang,
            "epg_url": epg_url,
            "epg_id": cid,
        })

    return stations


def write_readme(stations: list) -> None:
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        "# Akashvani (All India Radio) Live Stations",
        "",
        "Automated daily mirror of All India Radio live stream URLs from [Akashvani](https://akashvani.gov.in/radio/live.php) for WebRadio OS.",
        "",
        f"*Last updated: {now_str} UTC*",
        "",
        "| Channel Name | Stream URL | State | Language | Programme Guide |",
        "| --- | --- | --- | --- | --- |",
    ]
    for s in stations:
        epg = f"[EPG]({s['epg_url']})" if s.get("epg_url") else ""
        lines.append(
            f"| {s['name']} | [Stream]({s['stream_url']}) | {s['state']} | {s['language']} | {epg} |"
        )
    lines.append("")
    with open(README_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main() -> None:
    page_html = fetch_html(LIVE_URL)
    stations = parse_stations(page_html)
    if len(stations) < 50:
        raise SystemExit(f"Parsed only {len(stations)} stations; aborting.")

    with open(STATIONS_FILE, "w", encoding="utf-8") as f:
        json.dump(stations, f, indent=2, ensure_ascii=False)
        f.write("\n")

    write_readme(stations)
    bg_cnt = sum(1 for s in stations if "bitgravity.com" in s["stream_url"].lower())
    print(f"[OK] Scraped {len(stations)} stations from live.php (remaining bitgravity={bg_cnt})")


if __name__ == "__main__":
    main()
