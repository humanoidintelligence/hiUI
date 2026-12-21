"""``hiui``: start the web app; ``hiui token``: MCP tokens of agent accounts."""

from __future__ import annotations

import os

# numpy's madvise(MADV_HUGEPAGE) on big arrays can trigger transparent-huge-page compaction
# that stalls the control loop for > 20 ms while recordings are saved. Must be set before numpy
# is first imported; set NUMPY_MADVISE_HUGEPAGE=1 yourself to keep numpy's default.
os.environ.setdefault("NUMPY_MADVISE_HUGEPAGE", "0")

import argparse  # noqa: E402
import socket  # noqa: E402
import webbrowser  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import List, Optional, Tuple  # noqa: E402

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
ALL_HOSTS = ("0.0.0.0", "::")
#: Pages ``--page`` can open: the web UI's ``data-page`` names.
PAGES = ("overview", "motion", "info", "cameras", "joints", "skills", "log", "agent", "bench")


def lan_address() -> Optional[str]:
    """This machine's address on the network its default route uses (no packet is sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        return None if ip.startswith("127.") else ip
    except OSError:
        return None


def loopback_url(host: str, port: int) -> str:
    """The address another process on this machine reaches a server listening on ``host`` at.

    A wildcard maps to the loopback of its family (``0.0.0.0`` to ``127.0.0.1``, ``::`` to
    ``::1``); one specific address is used as is. IPv6 addresses go in brackets.
    """
    local = {"0.0.0.0": "127.0.0.1", "localhost": "127.0.0.1", "::": "::1"}.get(host, host)
    return f"http://[{local}]:{port}" if ":" in local else f"http://{local}:{port}"


def data_home() -> Path:
    """hiUI's data folder: ``$HIUI_HOME``, else ``~/.cache/hiui``.

    ``$HIAPP_HOME`` (the name before 0.0.7, when hiUI was called hiApp) is still read when
    ``$HIUI_HOME`` is not set.
    """
    env = os.environ.get("HIUI_HOME") or os.environ.get("HIAPP_HOME")
    return Path(env).expanduser() if env else Path.home() / ".cache" / "hiui"


#: Where the accounts file was before 0.0.7, newest first; one of them is still used when
#: the new default does not exist. hiUI was called hiApp before 0.0.7.
OLD_USERS = (Path("~/.cache/hiapp/users.json"), Path("~/.hiapp/users.json"))


def users_file(explicit: Optional[Path]) -> Tuple[Path, str]:
    """The accounts file to use, and a note to print (``""`` when there is none).

    ``--users`` wins. Otherwise ``data_home()/users.json``; when that does not exist yet but
    an old one (:data:`OLD_USERS`) does, the old file is kept so its accounts still work.
    """
    if explicit is not None:
        return explicit, ""
    new = data_home() / "users.json"
    if not new.exists():
        for candidate in OLD_USERS:
            old = candidate.expanduser()
            if old.is_file():
                return old, (f"hiUI accounts: using the old file {old}; the default is now {new} "
                             "(move it there, or pass --users)")
    return new, ""


def mcp_hosts(host: str, extra: List[str]) -> Tuple[str, ...]:
    """Host names a ``/mcp`` request's ``Host`` may give besides this machine's: the address
    hiUI listens on, for a wildcard this machine's network address and name, and ``extra``
    (``--mcp-host``, e.g. a tunnel's name)."""
    names = list(extra)
    if host in ALL_HOSTS:
        lan = lan_address()
        names += [n for n in (lan, socket.gethostname()) if n]
    elif host not in LOCAL_HOSTS:
        names.append(host)
    return tuple(dict.fromkeys(n.lower() for n in names))


def token_main(argv: List[str]) -> int:
    """``hiui token issue|list|revoke``: MCP bearer tokens of agent accounts.

    Run by whoever may read and write the accounts file (the person who runs the server: the
    same trust as editing that file). The token is printed once, by ``issue``, and never
    stored; the server reads the token file again when it changes, so no restart is needed.
    """
    from datetime import datetime

    from hiui.auth import AuthError, TokenStore, UserStore, tokens_path

    parser = argparse.ArgumentParser(
        prog="hiui token", description="MCP tokens of agent accounts (for POST /mcp with "
        "--login or off this machine). The token file is next to the accounts file.")
    parser.add_argument("--users", type=Path, default=None,
                        help="Accounts file (default: $HIUI_HOME/users.json).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("issue", help="Make a token for an approved agent account; printed once.")
    p.add_argument("account")
    sub.add_parser("list", help="The tokens: id, account, when made, still valid (never the token).")
    p = sub.add_parser("revoke", help="Revoke one token by id, or every token of an account.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("id", nargs="?", help="Token id (from `hiui token list`).")
    g.add_argument("--account", help="Revoke every token of this account.")
    args = parser.parse_args(argv)
    path, note = users_file(args.users)
    if note:
        print(note)
    if not path.is_file():
        parser.error(f"no accounts file at {path} (start hiui --login and register first, "
                     "or pass --users)")
    users, tokens = UserStore(path), TokenStore(tokens_path(path))
    try:
        if args.cmd == "issue":
            tid, token = tokens.issue(users, args.account)
            print(f"MCP token {tid} for agent account {args.account!r} (shown this once; "
                  f"only its hash is kept in {tokens.path}):\n")
            print(token)
            print("\nSend it with every /mcp request:  Authorization: Bearer <token>")
            print("(hiAgent: HIAGENT_MCP_TOKEN=<token> hiagent run --mcp http://<host>:<port>/mcp)")
            print(f"Revoke it with:  hiui token revoke {tid}")
        elif args.cmd == "list":
            rows = tokens.list(users)
            if not rows:
                print("no MCP tokens")
            for r in rows:
                made = datetime.fromtimestamp(r["created"]).strftime("%Y-%m-%d %H:%M")
                print(f"{r['id']}  {r['user']:<20} {made}  "
                      f"{'valid' if r['valid'] else 'not valid (account gone, not an approved agent)'}")
        else:
            gone = tokens.revoke(args.id or "", args.account or "")
            if not gone:
                print("no such token" + (f" for {args.account!r}" if args.account else ""))
                return 1
            print("revoked " + ", ".join(gone))
    except AuthError as e:
        print(f"hiui token: {e}")
        return 1
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    import sys

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["token"]:
        return token_main(argv[1:])
    parser = argparse.ArgumentParser(
        prog="hiui", description="The interface for the hiAgent framework."
    )
    parser.add_argument("--config", help="Connect to this robot config at start "
                        "(a built-in name such as unitree_g1_mujoco, or a file).")
    parser.add_argument("--mode", default="sim", choices=("sim", "view", "control"),
                        help="How to connect with --config (default: sim).")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Address to listen on (default: this machine only).")
    parser.add_argument("--port", type=int, default=8600)
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser.")
    parser.add_argument("--page", choices=PAGES,
                        help="Page the browser opens on (default: overview).")
    parser.add_argument("--login", action="store_true",
                        help="Require an account even on this machine only (use behind a tunnel). "
                        "Listening on any other address always requires one.")
    parser.add_argument("--users", type=Path, default=None,
                        help="Accounts file (default: $HIUI_HOME/users.json, "
                        "$HIUI_HOME defaulting to ~/.cache/hiui).")
    parser.add_argument("--mcp-host", action="append", default=[], metavar="NAME",
                        help="Another host name /mcp answers to besides the listening "
                        "address (e.g. a tunnel's); may repeat.")
    # The Data page and its visualizer are not documented yet (unverified): hidden from --help.
    # --data: a directory of recorded datasets, one per subdirectory (env HIUI_DATA).
    # --viz: a dataset visualizer build to run behind /viz (env HIUI_VIZ).
    parser.add_argument("--data", type=Path, default=os.environ.get("HIUI_DATA") or None,
                        help=argparse.SUPPRESS)
    parser.add_argument("--viz", type=Path, default=os.environ.get("HIUI_VIZ") or None,
                        help=argparse.SUPPRESS)
    parser.add_argument("--bench", type=Path, default=os.environ.get("HIUI_BENCH_RESULTS") or None,
                        help="Directory of hiBench results the Bench page lists "
                        "(default: $HIUI_HOME/bench).")
    args = parser.parse_args(argv)
    if args.data is not None and not args.data.expanduser().is_dir():
        parser.error(f"--data {args.data}: not a directory")

    import uvicorn

    from hiui.auth import UserStore
    from hiui.data.datasets import DataRoot
    from hiui.server import create_app
    from hiui.robot.session import Session
    from hiui.data.viz import Visualizer

    # Anyone who can open the page can move the robot: off this machine, ask for an account.
    users = None
    if args.login or args.host not in LOCAL_HOSTS:
        args.users, note = users_file(args.users)
        if note:
            print(note)
        users = UserStore(args.users)
    data = DataRoot(args.data) if args.data is not None else None
    # The visualizer's server reads dataset files from this server over loopback (or, when it
    # listens on one other address only, there).
    visualizer = (Visualizer(args.viz, loopback_url(args.host, args.port) + "/datasets")
                  if args.viz is not None else None)
    from hiui.bench.results import ResultsRoot
    from hiui.bench.run import Launcher

    results = ResultsRoot(args.bench or data_home() / "bench")
    # Runs started from the page write under the results directory; their monitor sockets go
    # in a short path of hiUI's own (a socket path has a length limit).
    launcher = Launcher(results.root, live_dir=data_home() / "bench" / "live")
    app = create_app(users=users, data=data, visualizer=visualizer,
                     agent_log_dir=data_home() / "agent", results=results, launcher=launcher,
                     mcp_hosts=mcp_hosts(args.host, args.mcp_host))
    if args.config:
        from hiui.robot import motion
        from hiui.server import _config_ref, _motion_index

        s = Session(_config_ref(args.config), args.mode, name=args.config)
        s.motion = motion.active(args.config, _motion_index())
        s.start()
        app.state.sessions["session"] = s

    url = f"http://{'127.0.0.1' if args.host in ALL_HOSTS else args.host}:{args.port}/"
    print(f"hiUI: {url}")
    lan = lan_address() if args.host in ALL_HOSTS else None
    if lan:  # the address to open on a phone or another computer
        print(f"hiUI on the network: http://{lan}:{args.port}/")
    print(f"hiUI MCP: {url}mcp" + ("  (agent account token: hiui token issue <account>)"
                                   if users is not None else ""))
    if users is not None:
        print(f"hiUI accounts: {args.users}")
        if not users.has_users:
            print(f"hiUI setup code: {users.setup_code}  "
                  "(no accounts yet: register the admin with this code)")
    if data is not None:
        print(f"hiUI data: {data.root}")
    try:
        if visualizer is not None:
            if visualizer.start():
                print(f"hiUI visualizer: {url}viz/ (Node server on 127.0.0.1:{visualizer.port})")
            else:
                print(f"hiUI visualizer not started: {visualizer.problem() or 'see the log'}")
        if not args.no_browser:
            webbrowser.open(url + (f"#{args.page}" if args.page else ""))
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        if app.state.bench_live is not None:
            app.state.bench_live.close()
        launcher.close()
        if visualizer is not None:
            visualizer.stop()
        s = app.state.sessions.get("session")
        if s is not None:
            s.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
