#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin, urlparse

STATIONS_FILE = "stations.json"
USER_AGENT = "WebRadioOS-HLSHealthCheck/1.0"
MAX_READ_BYTES = 65536


def fetch_snippet(url: str, timeout: float, ctx: ssl.SSLContext) -> tuple[int, str, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.apple.mpegurl,application/x-mpegURL,*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        status = getattr(resp, "status", 200)
        final_url = resp.geturl() or url
        body = resp.read(MAX_READ_BYTES).decode("utf-8", errors="replace")
        return status, final_url, body


def pick_best_variant(master_text: str, base_url: str) -> str:
    lines = [ln.strip() for ln in master_text.splitlines() if ln.strip()]
    best_bw = -1
    best_uri = ""
    for i, ln in enumerate(lines):
        if ln.startswith("#EXT-X-STREAM-INF:"):
            bw_m = re.search(r"BANDWIDTH=(\d+)", ln)
            bw = int(bw_m.group(1)) if bw_m else 0
            for j in range(i + 1, len(lines)):
                if not lines[j].startswith("#"):
                    if bw >= best_bw:
                        best_bw = bw
                        best_uri = urljoin(base_url, lines[j])
                    break
    return best_uri


def check_station(station: dict, timeout: float, ctx: ssl.SSLContext) -> dict:
    name = station.get("name") or "(unnamed)"
    url = (station.get("stream_url") or "").strip()
    host = (urlparse(url).hostname or "unknown").lower()
    t0 = time.monotonic()

    try:
        status, final_url, body = fetch_snippet(url, timeout, ctx)
        if status != 200:
            return {
                "name": name, "host": host, "url": url,
                "status": "http_err", "detail": f"HTTP {status}",
                "fmp4": False, "master": False, "ms": int((time.monotonic() - t0) * 1000),
            }
        if "#EXTM3U" not in body:
            return {
                "name": name, "host": host, "url": url,
                "status": "not_hls", "detail": "HTTP 200 without #EXTM3U",
                "fmp4": False, "master": False, "ms": int((time.monotonic() - t0) * 1000),
            }

        is_master = "#EXT-X-STREAM-INF:" in body
        media_body = body
        if is_master:
            variant_url = pick_best_variant(body, final_url)
            if not variant_url:
                return {
                    "name": name, "host": host, "url": url,
                    "status": "empty_playlist", "detail": "Master playlist has no variant URI",
                    "fmp4": False, "master": True, "ms": int((time.monotonic() - t0) * 1000),
                }
            v_status, _, media_body = fetch_snippet(variant_url, timeout, ctx)
            if v_status != 200 or "#EXTM3U" not in media_body:
                return {
                    "name": name, "host": host, "url": url,
                    "status": "http_err", "detail": f"Variant HTTP {v_status}",
                    "fmp4": False, "master": True, "ms": int((time.monotonic() - t0) * 1000),
                }

        has_fmp4 = "#EXT-X-MAP:" in media_body
        has_segments = "#EXTINF:" in media_body
        st = "live" if has_segments else "empty_playlist"
        detail = "OK" if has_segments else "No #EXTINF segments (off-air/stalled)"
        return {
            "name": name, "host": host, "url": url,
            "status": st, "detail": detail,
            "fmp4": has_fmp4, "master": is_master, "ms": int((time.monotonic() - t0) * 1000),
        }

    except urllib.error.HTTPError as exc:
        return {
            "name": name, "host": host, "url": url,
            "status": "http_err", "detail": f"HTTP {exc.code}",
            "fmp4": False, "master": False, "ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        msg = str(exc).splitlines()[0][:80]
        return {
            "name": name, "host": host, "url": url,
            "status": "net_err", "detail": msg or type(exc).__name__,
            "fmp4": False, "master": False, "ms": int((time.monotonic() - t0) * 1000),
        }


def md_escape(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def write_summary(results: list[dict], elapsed_s: float) -> None:
    counts = Counter(r["status"] for r in results)
    total = len(results)
    live = counts["live"]
    fmp4_list = [r["name"] for r in results if r["fmp4"]]
    master_cnt = sum(1 for r in results if r["master"])
    host_totals = Counter(r["host"] for r in results)
    host_live = Counter(r["host"] for r in results if r["status"] == "live")
    issues = [r for r in results if r["status"] != "live"]

    print(
        f"[HLS] Checked {total} stations in {elapsed_s:.1f}s: "
        f"live={live}, empty={counts['empty_playlist']}, http_err={counts['http_err']}, "
        f"net_err={counts['net_err']}, not_hls={counts['not_hls']}, "
        f"master={master_cnt}, fmp4(EXT-X-MAP)={len(fmp4_list)}"
    )
    for host, htot in host_totals.most_common():
        print(f"  - {host}: {host_live[host]}/{htot} live")
    if fmp4_list:
        print(f"  - EXT-X-MAP stations ({len(fmp4_list)}): {', '.join(fmp4_list[:15])}")
    if issues:
        print(f"  - Non-live stations ({len(issues)}):")
        for r in issues[:25]:
            print(f"      * {r['name']} [{r['host']}] -> {r['detail']}")
        if len(issues) > 25:
            print(f"      ... and {len(issues) - 25} more")

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return

    lines = [
        "### HLS Stream Health Check (Non-Destructive)",
        "",
        f"- **Checked:** {total} stations in {elapsed_s:.1f}s",
        f"- **Live (`#EXTINF`):** {live}/{total} ({(live / total * 100):.1f}%)" if total else "- **Live:** 0",
        f"- **Off-air / empty playlist:** {counts['empty_playlist']} | **HTTP errors:** {counts['http_err']} | "
        f"**Network/timeout:** {counts['net_err']} | **Non-HLS:** {counts['not_hls']}",
        f"- **Master playlists:** {master_cnt} | **fMP4 (`#EXT-X-MAP`):** {len(fmp4_list)}",
        "",
        "| CDN Host | Live | Total |",
        "| --- | ---: | ---: |",
    ]
    for host, htot in host_totals.most_common():
        lines.append(f"| `{host}` | {host_live[host]} | {htot} |")
    lines.append("")

    if fmp4_list:
        lines.append(f"- **`#EXT-X-MAP` (fMP4) stations:** {', '.join(md_escape(n) for n in fmp4_list[:20])}")
        lines.append("")

    if issues:
        lines.append(f"<details><summary>Non-live / off-air stations ({len(issues)})</summary>")
        lines.append("")
        lines.append("| Station | Host | Result |")
        lines.append("| --- | --- | --- |")
        for r in issues[:60]:
            lines.append(f"| {md_escape(r['name'])} | `{r['host']}` | {md_escape(r['detail'])} |")
        if len(issues) > 60:
            lines.append(f"| *...and {len(issues) - 60} more* | | |")
        lines.append("")
        lines.append("</details>")
        lines.append("")

    with open(summary_path, "a", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser(description="Non-destructive HLS health probe for Akashvani stations.json")
    ap.add_argument("--file", default=STATIONS_FILE, help="Path to stations.json")
    ap.add_argument("--workers", type=int, default=12, help="Concurrent probe threads")
    ap.add_argument("--timeout", type=float, default=8.0, help="Per-request timeout in seconds")
    args = ap.parse_args()

    with open(args.file, "r", encoding="utf-8") as f:
        stations = json.load(f)

    ctx = ssl._create_unverified_context()
    t0 = time.monotonic()
    results = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = [pool.submit(check_station, s, args.timeout, ctx) for s in stations]
        for fut in as_completed(futs):
            results.append(fut.result())

    results.sort(key=lambda r: (r["status"] == "live", r["host"], r["name"].lower()))
    write_summary(results, time.monotonic() - t0)


if __name__ == "__main__":
    main()
