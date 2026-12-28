#!/usr/bin/env python3
"""Entrypoint for DealFinder-AI local web app."""
from __future__ import annotations

import argparse
import os
import threading
import webbrowser

from dotenv import load_dotenv
import uvicorn


def main() -> None:
    load_dotenv()

    default_host = os.environ.get("HOST", "127.0.0.1")
    try:
        default_port = int(os.environ.get("PORT", "8000"))
    except ValueError:
        default_port = 8000

    ap = argparse.ArgumentParser(description="DealFinder-AI local web app")
    ap.add_argument("--host", default=default_host, help="Bind host (default: 127.0.0.1)")
    ap.add_argument("--port", type=int, default=default_port, help="Bind port (default: 8000)")
    ap.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    args = ap.parse_args()

    url = f"http://{args.host}:{args.port}"
    print(f"DealFinder-AI starting. Open {url}")

    if not args.no_browser:
        def _open() -> None:
            try:
                webbrowser.open(url)
            except Exception:
                pass

        threading.Timer(1.5, _open).start()

    uvicorn.run("app.server:app", host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()
