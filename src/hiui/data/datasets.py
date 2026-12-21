"""Recorded datasets under one data root: listed, and served read-only for the visualizer.

A dataset is a direct child directory of the root with a ``meta/info.json`` (LeRobot v3.0, as
``hirobot.record`` writes one per episode). Files are served at the Hugging Face Hub's URL layout,
``/datasets/<org>/<dataset>/resolve/main/<path>``, which is what the visualizer reads; ``<org>`` is
always :data:`ORG`. Reading needs only the standard library (no pyarrow).
"""

from __future__ import annotations

import hmac
import ipaddress
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

#: The one organisation name the data root is served under.
ORG = "local"
#: The one revision the data root is served at.
REVISION = "main"
#: Header the visualizer's Node server sends with its own requests for dataset files.
TOKEN_HEADER = "x-hiui-token"
#: Verdicts in ``meta/qc.jsonl`` (``hirobot.record.VERDICTS``).
VERDICTS = ("PASS", "FAIL", "UNREVIEWED")


def read_json(path: Path) -> Optional[dict]:
    """``path`` as a JSON object, or None when it is missing or not a JSON object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_jsonl(path: Path) -> List[dict]:
    """The JSON objects in ``path``, one per line; bad lines are skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def qc_summary(lines: List[dict], episodes: int) -> Dict[str, Any]:
    """Each episode's verdict from ``meta/qc.jsonl`` lines, and the count of each verdict.

    A later human line overrides earlier ones and the automatic one (``hirobot.record.qc``).
    An episode with no line counts as ``UNREVIEWED``. ``flags`` is the number of flags the
    recorder raised for the episode.
    """
    auto: Dict[int, dict] = {}
    human: Dict[int, dict] = {}
    for line in lines:
        ep, verdict = line.get("episode_index"), line.get("verdict")
        if not isinstance(ep, int) or isinstance(ep, bool) or verdict not in VERDICTS:
            continue
        (human if line.get("source") == "human" else auto)[ep] = line
    per = []
    for ep in range(max(episodes, 0)):
        line = human.get(ep) or auto.get(ep)
        flags = (auto.get(ep) or {}).get("flags")
        per.append({"episode_index": ep,
                    "verdict": line["verdict"] if line else "UNREVIEWED",
                    "source": ("human" if ep in human else "auto") if line else None,
                    "flags": len(flags) if isinstance(flags, list) else 0})
    counts = {v: sum(1 for p in per if p["verdict"] == v) for v in VERDICTS}
    return {"counts": counts, "episodes": per}


def inside(ds: Path, rel: str) -> Optional[Path]:
    """The file ``rel`` under the dataset directory ``ds``, or None when it is not a file there.

    ``ds`` is already resolved. Every symlink and ``..`` in ``rel`` is followed first, so a link
    that points out of ``ds`` is refused like a ``..`` that climbs out of it.
    """
    if not rel or "\0" in rel or Path(rel).is_absolute():
        return None
    try:
        real = (ds / rel).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not real.is_relative_to(ds) or not real.is_file():
        return None
    return real


def number(v: Any) -> Optional[float]:
    """``v`` when it is a JSON number (not a bool), else None."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def summary(ds: Path) -> Dict[str, Any]:
    """What the dataset list shows for the dataset directory ``ds``."""
    found = inside(ds, "meta/info.json")
    info = read_json(found) if found else None
    if info is None:
        return {"name": ds.name, "error": "meta/info.json is not a JSON object"}
    episodes = info.get("total_episodes")
    episodes = episodes if isinstance(episodes, int) and not isinstance(episodes, bool) else 0
    features = info.get("features") if isinstance(info.get("features"), dict) else {}
    found = inside(ds, "meta/hi/episode.json")
    hi = (read_json(found) if found else None) or {}
    found = inside(ds, "meta/qc.jsonl")
    return {
        "name": ds.name,
        "version": info.get("codebase_version"),
        "robot_type": info.get("robot_type"),
        "episodes": episodes,
        "frames": number(info.get("total_frames")),
        "fps": number(info.get("fps")),
        "task": hi.get("task") if isinstance(hi.get("task"), str) else None,
        "videos": sorted(k for k, f in features.items()
                         if isinstance(f, dict) and f.get("dtype") == "video"),
        "qc": qc_summary(read_jsonl(found) if found else [], episodes),
    }


class DataRoot:
    """The directory whose children are the datasets hiUI shows."""

    def __init__(self, root) -> None:
        self.root = Path(root).expanduser().resolve()

    def dataset(self, name: str) -> Optional[Path]:
        """The dataset directory ``name``: a real directory directly under the root, or None."""
        if not name or name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
            return None
        path = self.root / name
        try:
            real = path.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        # A symlink to a directory elsewhere is not a child of the root.
        if real.parent != self.root or inside(real, "meta/info.json") is None:
            return None
        return real

    def file(self, name: str, path: str) -> Optional[Path]:
        """The file ``path`` inside dataset ``name``, or None when it is not a file inside it."""
        ds = self.dataset(name)
        return inside(ds, path) if ds is not None else None

    def list(self) -> List[Dict[str, Any]]:
        """Every dataset under the root, most recently written first."""
        try:
            children = list(self.root.iterdir())
        except OSError:
            return []
        found = []
        for child in children:
            ds = self.dataset(child.name)
            try:
                if ds is not None:
                    found.append((-(ds / "meta" / "info.json").stat().st_mtime, ds.name, ds))
            except OSError:  # removed while listing
                continue
        return [summary(ds) for _, _, ds in sorted(found)]


def is_loopback(host: Optional[str]) -> bool:
    """True when ``host`` (a client address) is this machine's loopback address."""
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)  # ::ffff:127.0.0.1 on a dual-stack socket
    return (mapped or ip).is_loopback


def from_this_machine(request: Request) -> bool:
    """True when the request comes from loopback or from the address the server is bound to.

    With ``--host <one address>`` hiUI does not listen on loopback, so the visualizer's server
    reaches it on that address, and its requests come from there. A TCP source address on one
    of this host's own interfaces cannot be faked from another machine.
    """
    client = request.client.host if request.client else None
    if is_loopback(client):
        return True
    server = (request.scope.get("server") or (None,))[0]
    return bool(client) and client == server


def token_ok(request: Request, token: Optional[str]) -> bool:
    """True for a request from this machine (:func:`from_this_machine`) with the token."""
    sent = request.headers.get(TOKEN_HEADER)
    if not token or not sent or not from_this_machine(request):
        return False
    return hmac.compare_digest(sent.encode(), token.encode())


def register(app: FastAPI, data: Optional[DataRoot], viz_ready) -> None:
    """Add ``GET /api/datasets`` and the read-only file routes under ``/datasets``.

    ``viz_ready()`` says whether the visualizer can be opened (``/viz`` is served).
    """

    @app.get("/api/datasets")
    def list_datasets():
        return {"configured": data is not None, "viz": bool(viz_ready()),
                "datasets": data.list() if data is not None else []}

    @app.api_route("/datasets/{org}/{name}/resolve/{revision}/{path:path}",
                   methods=["GET", "HEAD"], include_in_schema=False)
    def dataset_file(org: str, name: str, revision: str, path: str):
        if data is None:
            raise HTTPException(404, "no data directory (start hiui with --data DIR)")
        found = data.file(name, path) if org == ORG and revision == REVISION else None
        if found is None:
            raise HTTPException(404, "no such file")
        # Starlette answers Range requests (206, Content-Range; 416 past the end).
        return FileResponse(found, headers={"Cache-Control": "no-cache"})
