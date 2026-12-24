"""Command line for running Tide and deciding who may talk to whom."""

from __future__ import annotations

import argparse
import os
import sys
import time

from .store import Store, TideError


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tide", description="A permissioned message bus for AI agents.")
    p.add_argument("--db", default=os.environ.get("TIDE_DB", "tide.db"), help="database file (or set TIDE_DB)")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("serve", help="run the server")
    c.add_argument("--host", default="127.0.0.1")
    c.add_argument("--port", type=int, default=8787)
    c = sub.add_parser("add", help="register an agent and print its token once")
    c.add_argument("name")
    c.add_argument("--group")
    c.add_argument("--about", default="")
    for name, text in (("rotate", "replace an agent's token"), ("remove", "delete an agent, its rules and its mail")):
        sub.add_parser(name, help=text).add_argument("name")
    for name, text in (("allow", "let SENDER message RECIPIENT"), ("deny", "remove that rule")):
        c = sub.add_parser(name, help=text, description="Each side is a name, group:<name>, or '*'.")
        c.add_argument("sender")
        c.add_argument("recipient")
        c.add_argument("--both", action="store_true", help="apply in both directions")
    sub.add_parser("list", help="show agents and rules")
    sub.add_parser("log", help="show recent messages").add_argument("-n", type=int, default=50)
    sub.add_parser("purge", help="delete old acknowledged messages").add_argument("--days", type=float, default=30)

    a = p.parse_args(argv)
    os.umask(0o077)  # the database holds everyone's mail
    store = Store(a.db)
    try:
        if a.cmd == "serve":
            import uvicorn

            from .server import build_app

            uvicorn.run(build_app(store), host=a.host, port=a.port)
        elif a.cmd == "add":
            print(store.add_agent(a.name, a.group, a.about))
        elif a.cmd == "rotate":
            print(store.rotate(a.name))
        elif a.cmd == "remove":
            store.remove_agent(a.name)
        elif a.cmd in ("allow", "deny"):
            pairs = [(a.sender, a.recipient)] + ([(a.recipient, a.sender)] if a.both else [])
            for s, r in pairs:
                if a.cmd == "allow":
                    store.allow(s, r)
                elif not store.deny(s, r):
                    raise TideError(f"No rule {s} -> {r}.")
        elif a.cmd == "list":
            for r in store.agents():
                seen = "never" if r["last_seen"] is None else time.strftime("%Y-%m-%d %H:%M", time.localtime(r["last_seen"]))
                print(f"{r['name']}  group={r['grp'] or '-'}  seen={seen}  {r['description']}")
            for r in store.rules():
                print(f"allow {r['sender']} -> {r['recipient']}")
        elif a.cmd == "log":
            for r in store.log(a.n):
                when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["sent"]))
                print(f"{when}  {r['sender']} -> {r['recipient']}  {'done' if r['acked'] else 'unread'}  {r['body']!r}")
        elif a.cmd == "purge":
            print(f"deleted {store.purge(a.days)}")
    except TideError as e:
        print(f"tide: {e}", file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
