"""hiBench runs under one results directory: listed and shown read-only (the Bench page).

A run is a ``hibench run --out X.json`` summary, its ``X.episodes.jsonl`` log, or both, anywhere
under the root (subdirectories included). The files are hiBench's public result format
(hiBench ``docs/api.md`` "Results" and "Episode log and resume", ``schema_version`` 1). This
module reads them with the standard library only: hiUI does not import hibench, which lives in
each suite's own environment.

A run that is still being written has a log and no summary (``hibench run`` writes the summary
when it ends), or a header without ``finished``. Its progress is recomputed from the log on every
read, the same way hiBench does: per task, the episodes that ran against the trials the suite
expects; no average until every task is complete.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

#: Layouts of the result files this module reads (hiBench ``SCHEMA_VERSION``).
SCHEMAS = (1,)
SUMMARY_SUFFIX = ".json"
LOG_SUFFIX = ".episodes.jsonl"
#: A log written to within this many seconds, with no ``finished``, counts as running.
LIVE_S = 120.0
#: At most this many runs are listed (newest first) and files read per listing.
MAX_RUNS = 200
#: Result files larger than this are not read (a broken or foreign file).
MAX_BYTES = 64 * 1024 * 1024
#: Strings from the files (instructions, errors, names) are cut to this many characters.
TEXT_MAX = 300
#: Why an episode ended (hiBench ``EpisodeRecord.ended``).
ENDED = ("success", "done", "max_steps", "max_wall_s", "policy_returned", "error")


def _cut(v: Any, n: int = TEXT_MAX) -> str:
    s = "" if v is None else str(v)
    return s if len(s) <= n else s[:n - 1] + "…"


def _int(v: Any) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if math.isfinite(v) else None


def _small(path: Path) -> bool:
    try:
        return path.stat().st_size <= MAX_BYTES
    except OSError:
        return False


def read_summary(path: Path) -> Optional[dict]:
    """The summary JSON at ``path``, or None when it is missing, too big or not one."""
    if not _small(path):
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or "per_task" not in data or "benchmark" not in data:
        return None
    return data


def read_log(path: Path) -> Tuple[Optional[dict], List[dict]]:
    """``(header meta, episode records)`` of the log at ``path``.

    Like hiBench's ``read_episodes``, a last line without a newline (a write cut short) is
    dropped; unlike it, a bad line is skipped instead of raising, since a page should still
    show the rest. ``(None, [])`` when the file has no header.
    """
    if not _small(path):
        return None, []
    try:
        data = path.read_bytes()
    except OSError:
        return None, []
    lines = data.split(b"\n")[:-1]   # the part after the last newline is unfinished
    meta: Optional[dict] = None
    records: List[dict] = []
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if i == 0 or (meta is None and "header" in row):
            if isinstance(row.get("header"), dict):
                meta = row["header"]
                continue
        if _int(row.get("task_id")) is not None and _int(row.get("trial")) is not None:
            records.append(row)
    return meta, records


def episode(r: dict) -> Dict[str, Any]:
    """One episode record as the page shows it (known fields only, strings cut)."""
    ended = r.get("ended") if isinstance(r.get("ended"), str) else ""
    metrics = r.get("metrics") if isinstance(r.get("metrics"), dict) else {}
    return {
        "task_id": _int(r.get("task_id")), "trial": _int(r.get("trial")),
        "seed": _int(r.get("seed")), "success": r.get("success") is True,
        "ended": _cut(ended, 40), "error": _cut(r.get("error")),
        "steps": _int(r.get("steps")), "sim_s": _num(r.get("sim_s")),
        "wall_s": _num(r.get("wall_s")), "reward": _num(r.get("reward")),
        "self_success": r.get("self_success") if isinstance(r.get("self_success"), bool) else None,
        "self_summary": _cut(r.get("self_summary")),
        "metrics": {_cut(k, 60): _num(v) for k, v in list(metrics.items())[:20]},
    }


def wilson(successes: int, n: int, z: float = 1.959963984540054) -> Optional[List[float]]:
    """95% Wilson interval, as hiBench's ``stats.wilson_interval`` (``[0, 1]`` for n = 0)."""
    if n <= 0:
        return [0.0, 1.0]
    p = successes / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return [max(0.0, center - half), min(1.0, center + half)]


def _dedupe(records: Iterable[dict]) -> List[dict]:
    """One record per ``(task_id, trial)``, the last one written (a resumed log appends)."""
    seen: Dict[Tuple[int, int], dict] = {}
    for r in records:
        seen[(r["task_id"], r["trial"])] = r
    return [seen[k] for k in sorted(seen)]


def _tasks_from_log(meta: dict, records: List[dict],
                    known: Dict[int, dict]) -> List[Dict[str, Any]]:
    """Per task: episodes run, successes, rate, interval; trials expected when known."""
    trials = _int((meta.get("spec") or {}).get("trials"))
    by: Dict[int, List[dict]] = {}
    for r in records:
        by.setdefault(r["task_id"], []).append(r)
    ids = [i for i in meta.get("task_ids") or [] if _int(i) is not None] or sorted(by)
    out = []
    for tid in ids:
        rs = by.get(tid, [])
        k = known.get(tid, {})
        expected = _int(k.get("episodes")) or trials
        wins = sum(1 for r in rs if r.get("success") is True)
        out.append({"task_id": tid, "name": _cut(k.get("name")),
                    "instruction": _cut(k.get("instruction")),
                    "episodes": len(rs), "expected": expected, "successes": wins,
                    "success_rate": wins / len(rs) if rs else None,
                    "success_ci95": wilson(wins, len(rs)) if rs else None,
                    "complete": expected is not None and len(rs) >= expected})
    return out


def _tasks_from_summary(data: dict, records: List[dict]) -> List[Dict[str, Any]]:
    by: Dict[int, int] = {}
    for r in records:
        by[r["task_id"]] = by.get(r["task_id"], 0) + 1
    out = []
    for t in data.get("per_task") or []:
        if not isinstance(t, dict) or _int(t.get("task_id")) is None:
            continue
        tid = t["task_id"]
        expected = _int(t.get("episodes"))
        ran = by.get(tid, expected or 0)
        ci = t.get("success_ci95")
        out.append({"task_id": tid, "name": _cut(t.get("name")),
                    "instruction": _cut(t.get("instruction")),
                    "episodes": ran, "expected": expected,
                    "successes": _int(t.get("successes")) or 0,
                    "success_rate": _num(t.get("success_rate")),
                    "success_ci95": ([_num(ci[0]), _num(ci[1])]
                                     if isinstance(ci, list) and len(ci) == 2 else None),
                    "complete": expected is not None and ran >= expected})
    return out


def _average(tasks: List[dict], suite_ids: Optional[List[int]]) -> Dict[str, Any]:
    """Micro / macro success over ``tasks``; ``None`` unless every suite task is complete.

    Same rule as hiBench's ``SuiteResult.summary``: a partial mean looks like a suite score and
    is not one. Only the micro interval is computed here (Wilson); the macro interval is taken
    from a summary file when there is one.
    """
    ids = set(suite_ids) if suite_ids else {t["task_id"] for t in tasks}
    done = {t["task_id"] for t in tasks if t["complete"]}
    complete = bool(ids) and ids <= done
    episodes = sum(t["episodes"] for t in tasks)
    out: Dict[str, Any] = {"complete": complete, "tasks_complete": len(ids & done),
                           "tasks_expected": len(ids), "episodes": episodes,
                           "micro_success_rate": None, "micro_ci95": None,
                           "macro_success_rate": None, "macro_ci95": None}
    rates = [t["success_rate"] for t in tasks if t["task_id"] in ids]
    if complete and episodes and all(r is not None for r in rates):
        wins = sum(t["successes"] for t in tasks if t["task_id"] in ids)
        n = sum(t["episodes"] for t in tasks if t["task_id"] in ids)
        out["micro_success_rate"] = wins / n
        out["micro_ci95"] = wilson(wins, n)
        out["macro_success_rate"] = sum(rates) / len(rates)
    return out


def _summary_average(data: dict) -> Optional[Dict[str, Any]]:
    s = data.get("summary")
    if not isinstance(s, dict):
        return None
    keys = ("complete", "tasks_complete", "tasks_expected", "episodes", "micro_success_rate",
            "micro_ci95", "macro_success_rate", "macro_ci95")
    return {k: s.get(k) for k in keys}


class Run:
    """One run: its summary file, its log, or both (same stem)."""

    def __init__(self, root: Path, summary: Optional[Path], log: Optional[Path]) -> None:
        self.root = root
        self.summary = summary
        self.log = log

    @property
    def id(self) -> str:
        """Path of the run relative to the root, without the suffix (URL-safe after quoting)."""
        p = self.summary or self.log
        assert p is not None
        rel = p.relative_to(self.root).as_posix()
        return rel[:-len(SUMMARY_SUFFIX)] if self.summary else rel[:-len(LOG_SUFFIX)]

    def mtime(self) -> float:
        best = 0.0
        for p in (self.summary, self.log):
            try:
                if p is not None:
                    best = max(best, p.stat().st_mtime)
            except OSError:
                pass
        return best

    def load(self, full: bool = False, now: Optional[float] = None) -> Dict[str, Any]:
        """What the list (``full=False``) or the run's page (``full=True``) shows."""
        now = time.time() if now is None else now
        data = read_summary(self.summary) if self.summary else None
        meta, log_records = read_log(self.log) if self.log else (None, [])
        records = _dedupe(log_records)
        if data is not None and not records:
            records = [r for r in data.get("per_episode") or [] if isinstance(r, dict)
                       and _int(r.get("task_id")) is not None and _int(r.get("trial")) is not None]
        meta = (data or {}).get("meta") if isinstance((data or {}).get("meta"), dict) else meta
        meta = meta if isinstance(meta, dict) else {}
        schema = _int(meta.get("schema_version"))
        if data is not None:
            tasks = _tasks_from_summary(data, records)
            average = _summary_average(data) or _average(tasks, meta.get("suite_task_ids"))
        else:
            tasks = _tasks_from_log(meta, records, {})
            average = _average(tasks, meta.get("suite_task_ids"))
        spec = meta.get("spec") if isinstance(meta.get("spec"), dict) else {}
        mtime = self.mtime()
        finished = meta.get("finished") or (data or {}).get("meta", {}).get("finished")
        running = data is None and not finished and now - mtime < LIVE_S
        state = "finished" if (data is not None or finished) else ("running" if running
                                                                    else "stopped")
        expected = sum(t["expected"] or 0 for t in tasks)
        out: Dict[str, Any] = {
            "id": self.id,
            "benchmark": _cut((data or {}).get("benchmark") or spec.get("benchmark"), 80),
            "policy": _cut(spec.get("policy"), 80),
            "state": state,
            "schema_version": schema,
            "schema_ok": schema in SCHEMAS if schema is not None else None,
            "host": _cut(meta.get("host"), 80),
            "started": _cut(meta.get("started"), 40),
            "finished": _cut(finished, 40),
            "modified": mtime,
            "episodes": len(records),
            "episodes_expected": expected or None,
            "summary": average,
            "files": {"summary": self.summary.name if self.summary else None,
                      "log": self.log.name if self.log else None},
        }
        if full:
            out.update({
                "spec": json.loads(json.dumps(spec, default=str)) if spec else {},
                "versions": meta.get("versions") if isinstance(meta.get("versions"), dict) else {},
                "tasks": tasks,
                "groups": (data or {}).get("groups") if isinstance((data or {}).get("groups"),
                                                                   dict) else {},
                "per_episode": [episode(r) for r in records],
                "ended_counts": {k: sum(1 for r in records if r.get("ended") == k) for k in ENDED},
            })
        return out


class ResultsRoot:
    """The directory hiUI lists hiBench runs from (read-only, subdirectories included)."""

    def __init__(self, root) -> None:
        self.root = Path(root).expanduser().resolve()

    def _scan(self) -> List[Run]:
        if not self.root.is_dir():
            return []
        stems: Dict[Path, Dict[str, Path]] = {}
        try:
            paths = sorted(self.root.rglob("*.json*"))
        except OSError:
            return []
        for p in paths:
            try:
                real = p.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            # A symlink out of the root is not a run under it.
            if not real.is_relative_to(self.root) or not real.is_file():
                continue
            name = p.name
            if name.endswith(LOG_SUFFIX):
                stems.setdefault(p.with_name(name[:-len(LOG_SUFFIX)]), {})["log"] = p
            elif name.endswith(SUMMARY_SUFFIX) and not name.endswith(".live.json"):
                stems.setdefault(p.with_name(name[:-len(SUMMARY_SUFFIX)]), {})["summary"] = p
        runs = []
        for files in stems.values():
            s, log = files.get("summary"), files.get("log")
            if s is not None and read_summary(s) is None:
                s = None   # some other JSON file
            if s is None and log is None:
                continue
            runs.append(Run(self.root, s, log))
        return runs

    def list(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """Every run under the root, most recently written first."""
        runs = sorted(self._scan(), key=lambda r: -r.mtime())[:MAX_RUNS]
        out = []
        for r in runs:
            item = r.load(now=now)
            if item["benchmark"] or item["episodes"]:
                out.append(item)
        return out

    def run(self, run_id: str) -> Optional[Run]:
        """The run ``run_id`` (as :attr:`Run.id`), or None when there is none under the root."""
        if not run_id or "\0" in run_id or run_id.startswith("/") or "\\" in run_id:
            return None
        if any(part in ("", ".", "..") for part in run_id.split("/")):
            return None
        for r in self._scan():
            if r.id == run_id:
                return r
        return None


def register(app: Any, results: Optional[ResultsRoot]) -> None:
    """Add ``GET /api/bench/runs`` and ``GET /api/bench/runs/{id}`` (read-only)."""
    from fastapi import HTTPException

    @app.get("/api/bench/runs")
    def list_runs():
        return {"root": str(results.root) if results is not None else None,
                "runs": results.list() if results is not None else []}

    @app.get("/api/bench/runs/{run_id:path}")
    def get_run(run_id: str):
        r = results.run(run_id) if results is not None else None
        if r is None:
            raise HTTPException(404, f"no hiBench run {run_id!r} under the results directory")
        return r.load(full=True)
