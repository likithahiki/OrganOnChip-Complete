"""Check a running dashboard the way a browser loads it.

  backend\\.venv\\Scripts\\python tools\\check_site.py [http://127.0.0.1:8000]

Prints OK/PROBLEM for: page HTML, JavaScript/CSS bundles (and their content types), fonts,
API, device connection and live readings. Exit code 0 when everything is fine.
"""

from __future__ import annotations

import re
import sys
import time

import httpx


def main() -> int:
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
    problems = 0

    def report(ok: bool, what: str, detail: str = "") -> None:
        nonlocal problems
        problems += 0 if ok else 1
        print(f"[{'OK' if ok else 'PROBLEM'}] {what}" + (f" - {detail}" if detail else ""), flush=True)

    c = httpx.Client(base_url=base, timeout=10, follow_redirects=True)
    try:
        r = c.get("/")
    except httpx.HTTPError as exc:
        report(False, f"connect to {base}", f"{type(exc).__name__}: {exc}. Is the backend running?")
        return 1
    report(r.status_code == 200 and 'id="root"' in r.text, "dashboard page", f"HTTP {r.status_code}")
    if r.status_code != 200:
        print(r.text[:400])
        return 1
    scripts = re.findall(r'<script[^>]+src="([^"]+)"', r.text)
    styles = re.findall(r'<link[^>]+href="([^"]+\.css)"', r.text)
    report(bool(scripts), "page references a JavaScript bundle", ", ".join(scripts))
    for src in scripts:
        js = c.get(src)
        ctype = js.headers.get("content-type", "")
        report(js.status_code == 200 and "javascript" in ctype and len(js.content) > 1000,
               f"JavaScript {src}", f"HTTP {js.status_code}, {ctype}, {len(js.content)} bytes")
    for href in styles:
        css = c.get(href)
        ctype = css.headers.get("content-type", "")
        report(css.status_code == 200 and "text/css" in ctype, f"stylesheet {href}", f"HTTP {css.status_code}, {ctype}")
        fonts = re.findall(r"url\((/assets/[^)]+\.woff2)\)", css.text)
        if fonts:
            f = c.get(fonts[0])
            report(f.status_code == 200, "font file", f"{fonts[0]} HTTP {f.status_code}")
    st = c.get("/api/v1/system/status")
    report(st.status_code == 200, "API /api/v1/system/status", f"HTTP {st.status_code}")
    if st.status_code == 200:
        devices = None
        for _ in range(20):
            devices = c.get("/api/v1/devices").json()
            if any(d["status"] == "connected" for d in devices):
                break
            time.sleep(1)
        connected = any(d["status"] == "connected" for d in devices or [])
        report(connected, "device connected",
               ", ".join(f"{d['device_id']}={d['status']}" for d in devices or []) or "no devices")
        latest = c.get("/api/v1/telemetry/latest").json()
        fresh = [m["measurement_key"] for m in latest if not m["stale"]]
        report(bool(fresh), "live readings", f"fresh: {', '.join(fresh) or 'none'}")
        if not connected:
            print("          No device is sending data. Expected with start.cmd --no-sim and no ESP32 connected;"
                  " otherwise check data/logs/simulator.log.", flush=True)
    print(f"\n{'All checks passed' if problems == 0 else f'{problems} problem(s)'} for {base}")
    return 0 if problems == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
