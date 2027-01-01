#!/usr/bin/env python3
"""Cross-platform launcher for Profile Filler.

Starts the local FastAPI/Uvicorn server on 127.0.0.1:8000 and automatically
opens Chrome (or the system default browser) once the server is ready.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from app.config import DEFAULT_HOST, DEFAULT_PORT


def _is_port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) != 0


def _open_in_chrome_or_default(url: str) -> None:
    """Prefer Google Chrome if installed; otherwise open the system default browser."""
    system = platform.system()
    try:
        if system == "Darwin":
            chrome_app = "/Applications/Google Chrome.app"
            if shutil.which("open"):
                result = subprocess.run(
                    ["open", "-a", chrome_app, url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
                if result.returncode == 0:
                    return
        elif system == "Windows":
            for candidate in (
                shutil.which("chrome"),
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            ):
                if candidate and os.path.exists(candidate):
                    try:
                        subprocess.Popen(
                            [candidate, url],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        return
                    except OSError:
                        continue
        else:
            for name in ("google-chrome", "chromium", "chromium-browser"):
                exe = shutil.which(name)
                if exe:
                    subprocess.Popen(
                        [exe, url],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
    except Exception:
        pass

    webbrowser.open(url, new=2)


def _wait_and_open_browser(url: str, health_url: str, timeout_sec: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    _open_in_chrome_or_default(url)
                    return
        except Exception:
            time.sleep(0.25)


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch the local Profile Filler web app.")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Bind port (default: 8000)")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Start the server without opening a browser window.",
    )
    args = parser.parse_args()

    if not _is_port_available(args.host, args.port):
        print(
            f"[Profile Filler] Port {args.port} on {args.host} is already in use.\n"
            f"If Profile Filler is already running, open http://{args.host}:{args.port} in your browser,\n"
            f"or launch with a different port: python run.py --port 8010",
            file=sys.stderr,
        )
        return 1

    url = f"http://{args.host}:{args.port}"
    health_url = f"{url}/api/health"
    print(f"[Profile Filler] Starting local server at {url}")
    print("[Profile Filler] Press Ctrl+C in this window to stop the app.")

    if not args.no_browser:
        threading.Thread(
            target=_wait_and_open_browser,
            args=(url, health_url),
            daemon=True,
        ).start()

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
