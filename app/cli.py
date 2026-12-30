"""Command line: python -m app.cli <command>

  hash-password            print an ADMIN_PASSWORD_HASH for .env (prompts for the password)
  init-db                  create tables
  monitor [--sources a,b] [--lookback N]   run one monitoring pass now (use from system cron if you prefer)
  check-sources            fetch each enabled source page and report what was parsed (no database writes)
"""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import sys


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hash-password")
    sub.add_parser("init-db")
    mon = sub.add_parser("monitor")
    mon.add_argument("--sources", default="")
    mon.add_argument("--lookback", type=int, default=None)
    sub.add_parser("check-sources")
    a = p.parse_args(argv)

    if a.cmd == "hash-password":
        from .auth import hash_password
        pw = getpass.getpass("New admin password: ")
        if len(pw) < 12:
            print("Use at least 12 characters.", file=sys.stderr)
            return 1
        if pw != getpass.getpass("Repeat: "):
            print("Passwords do not match.", file=sys.stderr)
            return 1
        print(hash_password(pw))
        return 0
    from . import db as m
    m.init_db()
    if a.cmd == "init-db":
        print("ok")
        return 0
    if a.cmd == "monitor":
        from .config import get_settings
        from .monitor import run_monitor
        from .sources import register_demo_source
        if get_settings().demo_mode:
            register_demo_source(get_settings().base_url)
        keys = [k for k in a.sources.split(",") if k] or None
        print(json.dumps(run_monitor(trigger="cli", source_keys=keys, lookback_days=a.lookback), indent=2, default=str))
        return 0
    if a.cmd == "check-sources":
        from .config import get_settings
        from .fetcher import FetchError, fetch
        from .sources import SOURCES, parse_listing
        for key in get_settings().sources_enabled:
            src = SOURCES[key]
            try:
                r = fetch(src.url, max_bytes=8 * 1024 * 1024)
                items = parse_listing(r.content.decode("utf-8", "replace"), src, r.url)
                print(f"[{key}] HTTP {r.status}: {len(items)} document links")
                for it in items[:5]:
                    print(f"   {it.raw_date or '?':>12}  {it.circular_number or '-':<22} {it.title[:80]}")
            except FetchError as e:
                print(f"[{key}] FAILED: {e}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
