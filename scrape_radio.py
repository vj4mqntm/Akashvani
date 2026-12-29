#!/usr/bin/env python3
import argparse
import gzip
import html
import json
import re
import ssl
import time
import urllib.request
from collections import Counter
from urllib.parse import urlparse, urlunparse

LIVE_URL = "https://akashvani.gov.in/radio/live.php"
DEFAULT_OUT = "_scraped_stations.json"
MIN_SCRAPED_STATIONS = 180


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


def extract_brace_block(text: str, open_brace_idx: int) -> str:
    """Return balanced {...} slice starting at open_brace_idx, respecting JS strings."""
    depth = 0
    in_sq = False
    in_dq = False
    i = open_brace_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if in_sq:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "'":
                in_sq = False
        elif in_dq:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_dq = False
        else:
            if ch == "'":
                in_sq = True
            elif ch == '"':
                in_dq = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[open_brace_idx:i + 1]
        i += 1
    return text[open_brace_idx:]


def clean_text(raw: str) -> str:
    s = re.sub(r"<[^>]+>", " ", raw or "")
    s = html.unescape(s)
    s = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", s).replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip()


def unescape_js_str(raw: str) -> str:
    return re.sub(r"\\(['\"\\/])", r"\1", raw or "")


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


def fetch_html(url: str, retries: int = 4) -> str:
    ctx = ssl._create_unverified_context()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Encoding": "gzip",
    }
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=25, context=ctx) as resp:
                data = resp.read()
                if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                    data = gzip.decompress(data)
                return data.decode("utf-8", errors="replace")
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                wait = 4 * attempt
                print(f"[WARN] Fetch attempt {attempt}/{retries} failed ({exc}); retrying in {wait}s...")
                time.sleep(wait)
    raise RuntimeError(f"Failed to fetch {url} after {retries} attempts: {last_err}")


def parse_channels_js(page_html: str) -> dict:
    m = re.search(r"(?:var|let|const)\s+channels\s*=\s*\{", page_html)
    if not m:
        raise RuntimeError("Could not find 'channels = {' in live.php")
    brace_pos = page_html.find("{", m.start())
    js_block = extract_brace_block(strip_js_comments(page_html[brace_pos:]), 0)

    entry_re = re.compile(r"(?:['\"](\d+)['\"]|\b(\d+))\s*:\s*\{([^}]*)\}", re.S)
    url_re = re.compile(r"\blive_url\s*:\s*(['\"])((?:\\.|(?!\1).)*)\1")
    name_re = re.compile(r"\bname\s*:\s*(['\"])((?:\\.|(?!\1).)*)\1")

    channels = {}
    for cid_q, cid_u, body in entry_re.findall(js_block):
        cid = cid_q or cid_u
        um = url_re.search(body)
        if not um:
            continue
        url = norm_url(unescape_js_str(um.group(2)))
        if not url.startswith(("http://", "https://")):
            continue
        nm = name_re.search(body)
        channels[cid] = {
            "stream_url": url,
            "js_name": clean_text(unescape_js_str(nm.group(2))) if nm else "",
        }
    return channels


def get_attr(tag_attrs: str, attr_name: str) -> str:
    m = re.search(rf'\b{attr_name}\s*=\s*(["\'])(.*?)\1', tag_attrs, re.S | re.I)
    return m.group(2).strip() if m else ""


def parse_stations(page_html: str) -> list:
    ch_map = parse_channels_js(page_html)
    li_re = re.compile(r"<li\b([^>]*)>(.*?)</li>", re.S | re.I)

    raw_items = []
    seen_cids = set()
    search_name_counts = {}

    for attrs, inner in li_re.findall(page_html):
        cls = get_attr(attrs, "class")
        if not re.search(r"\bselectchannel\b", cls, re.I):
            continue
        cid = get_attr(attrs, "data-channel")
        if not cid or cid not in ch_map or cid in seen_cids:
            continue
        seen_cids.add(cid)

        vis_m = re.search(r'<div\b[^>]*class=["\'][^"\']*\bchannel-name\b[^"\']*["\'][^>]*>(.*?)</div>', inner, re.S | re.I)
        srch_m = re.search(r'<p\b[^>]*class=["\'][^"\']*\bchannel-name\b[^"\']*["\'][^>]*>(.*?)</p>', inner, re.S | re.I)
        st_m = re.search(r'<p\b[^>]*class=["\'][^"\']*\bchannel-state\b[^"\']*["\'][^>]*>(.*?)</p>', inner, re.S | re.I)
        lg_m = re.search(r'<p\b[^>]*class=["\'][^"\']*\bchannel-language\b[^"\']*["\'][^>]*>(.*?)</p>', inner, re.S | re.I)
        epg_m = re.search(r"<a\b([^>]*\bepg-button\b[^>]*)>", inner, re.S | re.I)

        vis_name = clean_text(vis_m.group(1)) if vis_m else ""
        srch_name = clean_text(srch_m.group(1)) if srch_m else ""
        state = clean_text(st_m.group(1)) if st_m else "NATIONAL"
        lang = clean_text(lg_m.group(1)) if lg_m else "Hindi"
        epg_url = ""
        if epg_m:
            raw_epg = get_attr(epg_m.group(1), "href")
            if raw_epg.startswith(("http://", "https://")) and not raw_epg.endswith("/#"):
                epg_url = raw_epg

        key = srch_name.lower()
        if key:
            search_name_counts[key] = search_name_counts.get(key, 0) + 1

        raw_items.append((cid, vis_name, srch_name, state or "NATIONAL", lang or "Hindi", epg_url))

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

    orphans = sorted(set(ch_map) - seen_cids, key=lambda x: int(x))
    for cid in orphans:
        js_name = ch_map[cid]["js_name"]
        if not js_name:
            continue
        print(f"[ORPHAN] Recovered JS-only channel {cid}: {js_name} -> {ch_map[cid]['stream_url']}")
        stations.append({
            "name": js_name,
            "stream_url": ch_map[cid]["stream_url"],
            "state": "NATIONAL",
            "language": "Hindi",
            "epg_url": "",
            "epg_id": cid,
        })

    return stations


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT, help="Output JSON path (default: _scraped_stations.json)")
    args = ap.parse_args()

    page_html = fetch_html(LIVE_URL)
    stations = parse_stations(page_html)
    if len(stations) < MIN_SCRAPED_STATIONS:
        raise SystemExit(f"Parsed only {len(stations)} stations (< {MIN_SCRAPED_STATIONS}); aborting.")

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(stations, f, indent=2, ensure_ascii=False)
        f.write("\n")

    hosts = Counter((urlparse(s["stream_url"]).hostname or "").lower() for s in stations)
    bg_names = [s["name"] for s in stations if "bitgravity.com" in s["stream_url"].lower()]
    print(f"[OK] Scraped {len(stations)} stations from live.php -> {args.out}")
    print(f"[INFO] Scraped hosts: {dict(hosts)}")
    if bg_names:
        print(f"[INFO] Scraped bitgravity stations ({len(bg_names)}): {', '.join(bg_names)}")


if __name__ == "__main__":
    main()
