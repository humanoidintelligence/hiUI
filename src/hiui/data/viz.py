"""The LeRobot dataset visualizer as a side service: a Node process behind ``/viz``.

The build is huggingface/lerobot-dataset-visualizer with a small patch (base path ``/viz``,
data from hiUI's ``/datasets``, no calls to huggingface.co): a directory with a
``server.js``. :class:`Visualizer` runs that server on a free loopback port and stops it with
hiUI; :func:`register` proxies ``/viz/*`` to it, so the page is same-origin with hiUI, sits
behind hiUI's login and can be shown in an iframe.

The browser reads dataset files from ``/datasets`` itself, with its login cookie. The Node
server's own requests for them carry a random per-process token (env ``HIUI_TOKEN``, header
``X-HiUI-Token``) that hiUI accepts only from loopback.
"""

from __future__ import annotations

import http.client
import logging
import os
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

#: Where hiUI serves the visualizer; the build's ``basePath``.
PREFIX = "/viz"
#: Headers that belong to one connection, not to the message (RFC 9110 7.6.1).
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
              "trailer", "transfer-encoding", "upgrade"}
#: Request headers not passed on: hiUI's session cookie stays with hiUI, and the length is
#: set again for the body actually sent.
DROP_REQUEST = HOP_BY_HOP | {"cookie", "content-length"}
#: Bytes read from the upstream per chunk.
CHUNK = 64 * 1024
#: Seconds the upstream may take to answer, or between two chunks.
TIMEOUT = 60.0

NOT_BUILT = """<!doctype html><meta charset="utf-8"><title>Visualizer not available</title>
<body style="font:15px system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 16px">
<h2>The dataset visualizer is not available</h2><p>{reason}</p></body>"""


#: Node's entry point: exit when stdin (a pipe from hiUI) closes, then run the build's server.
#: The server file is the first argument after the script.
EXIT_WITH_PARENT = ("process.stdin.on('end',()=>process.exit(0));process.stdin.resume();"
                    "require(require('path').resolve(process.argv[1]));")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Visualizer:
    """The visualizer's Node server, started from a build directory (``server.js`` in it).

    ``data_url`` is hiUI's ``/datasets`` as the Node server reaches it (on loopback).
    """

    def __init__(self, build_dir, data_url: str, node: Optional[str] = None,
                 port: Optional[int] = None) -> None:
        self.build_dir = Path(build_dir).expanduser().resolve()
        self.data_url = data_url
        self.node = node or shutil.which("node")
        self.port = port
        self.token = secrets.token_urlsafe(32)
        self.proc: Optional[subprocess.Popen] = None

    @property
    def url(self) -> Optional[str]:
        """The Node server's own address, or None when it is not running."""
        return f"http://127.0.0.1:{self.port}" if self.running else None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def problem(self) -> Optional[str]:
        """Why the visualizer cannot start, or None."""
        if not (self.build_dir / "server.js").is_file():
            return f"{self.build_dir} is not a visualizer build (no server.js in it)."
        if not self.node:
            return "Node.js (node) is not on PATH."
        return None

    def start(self, wait: float = 20.0) -> bool:
        """Start the server; True once it answers on its port (within ``wait`` seconds)."""
        why = self.problem()
        if why:
            logger.warning("hiUI: visualizer not started: %s", why)
            return False
        self.port = self.port or free_port()
        env = {**os.environ, "PORT": str(self.port), "HOSTNAME": "127.0.0.1",
               "DATASET_URL": self.data_url, "HIUI_TOKEN": self.token,
               "NODE_ENV": "production", "NEXT_TELEMETRY_DISABLED": "1"}
        # Its errors go to hiUI's own stderr (a pipe nobody reads would fill up and stall it).
        # Its stdin is a pipe hiUI never writes to: when hiUI dies without stopping it (killed),
        # the pipe closes and the server exits too.
        self.proc = subprocess.Popen([self.node, "-e", EXIT_WITH_PARENT, "server.js"],
                                     cwd=self.build_dir, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and self.running:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return True
            except OSError:
                time.sleep(0.1)
        logger.warning("hiUI: the visualizer did not come up on port %s", self.port)
        self.stop()  # not left half-started: /viz says it is not running
        return False

    def stop(self) -> None:
        """Stop the server and wait for it: SIGTERM, then SIGKILL after 5 s."""
        p, self.proc = self.proc, None
        if p is None:
            return
        if p.stdin is not None:
            p.stdin.close()
        if p.poll() is not None:
            return
        p.terminate()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def open_upstream(upstream: str, method: str, target: str, headers, body: bytes):
    """Send one request to ``upstream`` (``http://host:port``); the connection and its response.

    Blocking (``http.client``, the standard library): run it in a worker thread.
    """
    u = urlsplit(upstream)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=TIMEOUT)
    try:
        has_host = any(k.lower() == "host" for k, _ in headers)
        conn.putrequest(method, target, skip_host=has_host, skip_accept_encoding=True)
        for k, v in headers:
            conn.putheader(k, v)
        if body or method not in ("GET", "HEAD", "OPTIONS", "DELETE"):
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body or None)
        return conn, conn.getresponse()
    except BaseException:
        conn.close()
        raise


def register(app: FastAPI, viz) -> None:
    """Proxy ``/viz`` and ``/viz/*`` to ``viz.url`` (an object with ``url``, or None).

    Streams the response and passes status, Range and the upstream's headers through. When
    there is no visualizer, every ``/viz`` path answers 503 with a page saying how to build one;
    when there is, ``/viz/`` itself goes to hiUI's Data page.
    """

    async def proxy(request: Request, path: str = ""):
        upstream = getattr(viz, "url", None)
        if not upstream:
            reason = (viz.problem() if viz is not None and hasattr(viz, "problem") else None) \
                or ("hiUI was started without --viz." if viz is None
                    else "The visualizer's server is not running.")
            return HTMLResponse(NOT_BUILT.format(reason=reason), status_code=503)
        if request.url.path in (PREFIX, PREFIX + "/"):
            # Its home page searches the Hugging Face Hub and plays a video from there.
            return RedirectResponse("/#data", status_code=302)
        target = request.url.path + ("?" + request.url.query if request.url.query else "")
        # The browser's Host goes on, so absolute URLs the visualizer builds point at hiUI.
        headers = [(k, v) for k, v in request.headers.items() if k.lower() not in DROP_REQUEST]
        body = await request.body()
        try:
            conn, resp = await run_in_threadpool(open_upstream, upstream, request.method,
                                                 target, headers, body)
        except (OSError, http.client.HTTPException) as e:
            return HTMLResponse(NOT_BUILT.format(reason=f"The visualizer did not answer ({e})."),
                                status_code=502)

        async def chunks():
            try:
                while True:
                    try:
                        chunk = await run_in_threadpool(resp.read1, CHUNK)
                    except (OSError, http.client.HTTPException):
                        return  # the server went away (stopped): end the response here
                    if not chunk:
                        return
                    yield chunk
            finally:
                conn.close()

        out = []
        for k, v in resp.getheaders():
            lk = k.lower()
            if lk in HOP_BY_HOP:
                continue
            if lk == "location" and v.startswith(upstream):
                v = v[len(upstream):] or "/"
            out.append((lk.encode("latin-1"), v.encode("latin-1")))
        # Closed here too: a client that goes away stops the stream before its finally runs.
        response = StreamingResponse(chunks(), status_code=resp.status,
                                     background=BackgroundTask(conn.close))
        # The upstream's bytes pass through as sent, so content-encoding and -length still hold.
        response.raw_headers = out
        return response

    methods = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    app.add_api_route(PREFIX, proxy, methods=methods, include_in_schema=False)
    app.add_api_route(PREFIX + "/{path:path}", proxy, methods=methods, include_in_schema=False)


__all__ = ["NOT_BUILT", "PREFIX", "Visualizer", "free_port", "open_upstream", "register"]
