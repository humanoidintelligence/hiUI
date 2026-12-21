"""Monitoring: thresholds and the alert rules behind ``Session.status()["alerts"]``.

The rules are pure functions of plain dicts and numbers (a snapshot, the current
and the previous status, the per-source age limits), so they never touch the
robot and run on whichever thread asks. The thresholds are generic defaults
until hiRobot reports per-model ones.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

LOOP_HZ_YELLOW = 0.8      # control loop below 80 % of control_hz: yellow
LOOP_HZ_RED = 0.5         #                       50 %: red
OBS_AGE_PERIODS = 5       # obs_age over 5 control periods: yellow
OBS_AGE_RED_S = 1.0       # over 1 s: red
STALE_PERIODS = 3.0       # a source older than 3 nominal periods: yellow (hiRobot stale_sources)
SOURCE_STOP_S = 1.0       # a source's seq unchanged for 1 s: red
TEMP_YELLOW_C = 60.0      # joint / board temperature
TEMP_RED_C = 70.0
SOC_YELLOW = 20.0         # battery, percent
SOC_RED = 10.0

#: The loop_hz rule waits this long after the session starts (the rate is still settling).
LOOP_HZ_GRACE_S = 2.0

RED = "red"
YELLOW = "yellow"


def limits(control_hz: Optional[float], end_effectors: Iterable[str] = (),
           cameras: Optional[Mapping[str, Optional[float]]] = None,
           periods: float = STALE_PERIODS) -> Dict[str, float]:
    """How old each source may get (s): hiRobot's ``stale_sources`` rule.

    ``periods / control_hz`` for ``body`` and every end-effector, ``periods / fps``
    for every camera that declares ``fps``. Sources with no nominal rate are left out.
    """
    out: Dict[str, float] = {}
    if control_hz:
        period = periods / float(control_hz)
        out["body"] = period
        for name in end_effectors:
            out[name] = period
    for name, fps in (cameras or {}).items():
        if fps:
            out[name] = periods / float(fps)
    return out


def _dur(s: float) -> str:
    return f"{s * 1000:.0f} ms" if s < 1.0 else f"{s:.1f} s"


def _num(x: Any) -> Optional[float]:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return float(x) if x == x else None  # NaN is unknown


def _alert(level: str, key: str, section: str, text: str,
           args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """One alert. ``text`` is English; ``args`` holds the display-ready values it was filled
    with, so the front end can translate by the kind (``key`` before the colon)."""
    return {"level": level, "key": key, "section": section, "text": text,
            "args": dict(args or {})}


def link_alerts(snapshot: Mapping[str, Any], limits: Mapping[str, float],
                unchanged: Optional[Mapping[str, float]] = None,
                check_loop_hz: bool = True) -> List[Dict[str, Any]]:
    """Control loop, observation age and per-source freshness.

    ``snapshot`` is ``Session.snapshot()``; ``unchanged`` maps every source seen so
    far to the seconds since its ``seq`` last changed.
    """
    out = []
    err = snapshot.get("error")
    if err:
        out.append(_alert(RED, "loop_error", "link", f"Control loop error: {err}",
                          {"error": str(err)}))
    hz = _num(snapshot.get("control_hz"))
    loop_hz = _num(snapshot.get("loop_hz"))
    if check_loop_hz and hz and loop_hz is not None and loop_hz < hz * LOOP_HZ_YELLOW:
        level = RED if loop_hz < hz * LOOP_HZ_RED else YELLOW
        got, want = f"{loop_hz:.1f}", f"{hz:g}"
        out.append(_alert(level, "loop_hz", "link",
                          f"Control loop {got} Hz (expected {want} Hz)",
                          {"hz": got, "target": want}))
    age = _num(snapshot.get("obs_age"))
    if age is not None:
        if age > OBS_AGE_RED_S:
            level = RED
        elif hz and age > OBS_AGE_PERIODS / hz:
            level = YELLOW
        else:
            level = None
        if level:
            out.append(_alert(level, "obs_age", "link", f"No observation for {_dur(age)}",
                              {"age": _dur(age)}))
    for name, src in sorted((snapshot.get("sources") or {}).items()):
        a, limit = _num((src or {}).get("age")), limits.get(name)
        if a is not None and limit is not None and a > limit:
            out.append(_alert(YELLOW, f"stale:{name}", "link",
                              f"Source {name} delayed {_dur(a)}",
                              {"source": name, "age": _dur(a)}))
    for name, s in sorted((unchanged or {}).items()):
        s = _num(s)
        if s is not None and s > SOURCE_STOP_S:
            age = f"{s:.1f} s"
            out.append(_alert(RED, f"stopped:{name}", "link",
                              f"Source {name} stopped for {age}",
                              {"source": name, "age": age}))
    return out


def _temp_alert(key: str, name: str, value: Any) -> Optional[Dict[str, Any]]:
    t = _num(value)
    if t is None or t <= TEMP_YELLOW_C:
        return None
    level = RED if t > TEMP_RED_C else YELLOW
    v = f"{t:.0f}"
    return _alert(level, key, "health", f"{name} temperature {v} °C",
                  {"name": name, "value": v})


def health_alerts(status: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Battery, joint and board temperatures, joint faults. Unreported fields give none."""
    out = []
    soc = _num((status.get("battery") or {}).get("soc"))
    if soc is not None and soc < SOC_YELLOW:
        level = RED if soc < SOC_RED else YELLOW
        pct = f"{soc:.0f}"
        out.append(_alert(level, "battery", "health", f"Battery {pct}%", {"soc": pct}))
    for name, value in (status.get("joint_temperature") or {}).items():
        a = _temp_alert(f"temp:{name}", name, value)
        if a:
            out.append(a)
    for name, value in (status.get("board_temperature") or {}).items():
        a = _temp_alert(f"temp:{name}", name, value)
        if a:
            out.append(a)
    for name, code in (status.get("joint_faults") or {}).items():
        code_text = f"0x{code:X}" if isinstance(code, int) else str(code)
        out.append(_alert(RED, f"joint_fault:{name}", "health",
                          f"Joint fault {name} {code_text}",
                          {"name": name, "code": code_text}))
    return out


def _increase(cur: Mapping[str, Any], prev: Mapping[str, Any], key: str) -> int:
    a, b = _num(cur.get(key)), _num(prev.get(key))
    return 0 if a is None or b is None else max(0, int(a - b))


def safety_alerts(snapshot: Mapping[str, Any], status: Mapping[str, Any],
                  previous: Optional[Mapping[str, Any]] = None) -> List[Dict[str, Any]]:
    """Fault, e-stop, preemption, and counters that rose since ``previous`` status."""
    out = []
    if status.get("fault"):
        fault = str(status["fault"])
        out.append(_alert(RED, "fault", "safety", f"Robot fault: {fault}", {"fault": fault}))
    if snapshot.get("estopped"):
        out.append(_alert(RED, "estop", "safety", "E-stopped"))
    if snapshot.get("lease_note"):
        note = str(snapshot["lease_note"])
        out.append(_alert(YELLOW, "preempted", "safety", note, {"note": note}))
    prev = previous or {}
    audit, prev_audit = status.get("audit") or {}, prev.get("audit") or {}
    n = _increase(audit, prev_audit, "refused")
    if n:
        reason = str((audit.get("last_refusal") or {}).get("reason") or "")
        out.append(_alert(YELLOW, "refused", "safety", f"Arbiter refused +{n}: {reason}",
                          {"n": n, "reason": reason}))
    sim = (status.get("safety") or {}).get("sim_check") or {}
    prev_sim = (prev.get("safety") or {}).get("sim_check") or {}
    n = _increase(sim, prev_sim, "rejected") + _increase(sim, prev_sim, "errors")
    if n:
        reason = str(sim.get("last_reason") or "")
        out.append(_alert(YELLOW, "sim_check", "safety",
                          f"Sim pre-check rejected +{n}: {reason}",
                          {"n": n, "reason": reason}))
    rows = _num(sim.get("failures_in_row"))
    if rows:
        count = int(round(rows))
        out.append(_alert(RED, "sim_check_row", "safety",
                          f"Sim pre-check failed {count} times in a row", {"n": count}))
    return out


def alerts(snapshot: Mapping[str, Any], status: Mapping[str, Any],
           previous: Optional[Mapping[str, Any]] = None,
           limits: Optional[Mapping[str, float]] = None,
           unchanged: Optional[Mapping[str, float]] = None,
           check_loop_hz: bool = True) -> List[Dict[str, Any]]:
    """Every alert, red first (stable within a level): link, health, safety."""
    out = (link_alerts(snapshot, limits or {}, unchanged, check_loop_hz)
           + health_alerts(status) + safety_alerts(snapshot, status, previous))
    return sorted(out, key=lambda a: a["level"] != RED)
