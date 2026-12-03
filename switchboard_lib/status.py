"""`switchboard.py status`: one screen on how the board and its helpers are doing."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Optional

from . import files, state
from .board import Board, BoardError
from .config import Config


def collect(cfg: Config, now: Optional[datetime] = None) -> dict:
    now = now or datetime.now(timezone.utc)
    board = Board(cfg)
    data: dict = {
        "board": str(cfg.board_path),
        "readable": True,
        "owner": cfg.owner,
        "lead_agent": cfg.lead_agent,
        "agents": cfg.agents,
        "timezone": cfg.timezone_note(),
        "quiet_hours": f"{cfg.quiet_start}-{cfg.quiet_end}",
        "quiet_now": cfg.in_quiet_hours(now),
        "beacon_inbox": str(cfg.beacon_inbox) if cfg.beacon_inbox else "",
        "beacon_key": bool(cfg.beacon_key_path and cfg.beacon_key_path.is_file()),
        "local_dir": str(cfg.local_dir),
    }
    try:
        board.check_readable()
        threads = board.threads()
        data["open"] = sum(1 for t in threads if not t.is_closed)
        data["closed_waiting_for_tidy"] = sum(1 for t in threads if t.is_closed)
        data["done"] = sum(1 for _ in board.thread_folders(include_done=True)) - len(threads)
        data["inbox_waiting"] = sum(1 for p in board.inbox.glob("*.md") if not p.name.startswith("."))
    except (BoardError, OSError) as e:
        data["readable"] = False
        data["error"] = str(e)

    data["board_writable"] = data["readable"] and can_write(cfg.board_path / "threads")
    data["beacon_inbox_writable"] = bool(cfg.beacon_inbox) and can_write(cfg.beacon_inbox)

    bridge = state.load(cfg.local_dir / "bridge_state.json", {})
    data["bridge_last_pass"] = bridge.get("last_pass", "")
    data["held_yellow"] = len(bridge.get("held", []))
    from .bridge import SingleInstance
    data["bridge_running"] = SingleInstance(cfg.local_dir / "bridge.lock").held_by_another()
    process = state.load(cfg.local_dir / "bridge_process.json", {})
    data["bridge_pid"] = process.get("pid") if data["bridge_running"] else None
    data["bridge_python"] = process.get("python", "") if data["bridge_running"] else ""
    audit = state.load(cfg.local_dir / "audit_state.json", {})
    data["last_audit"] = audit.get("last_run", "")
    data["last_audit_issues"] = audit.get("issues", None)
    zips = sorted(cfg.backup_dir.glob("switchboard-*.zip")) if cfg.backup_dir and cfg.backup_dir.is_dir() else []
    data["last_backup"] = zips[-1].name if zips else ""
    return data


def can_write(folder) -> bool:
    """Writes and removes a tiny hidden probe file (ignored by everything else) to prove the folder takes writes."""
    try:
        probe = files.write_atomic(folder / f"{files.TEMP_PREFIX}status-probe", "ok", overwrite=True)
        probe.unlink()
        return True
    except OSError:
        return False


def describe(d: dict) -> str:
    lines = [f"Board:        {d['board']}" + ("" if d["readable"] else f"  (NOT READABLE: {d.get('error', '')})")
             + ("" if not d["readable"] or d["board_writable"] else "  (NOT WRITABLE: agents can't post)")]
    if d["readable"]:
        lines.append(f"Threads:      {d['open']} open, {d['closed_waiting_for_tidy']} closed waiting for tidy, "
                     f"{d['done']} in done/, {d['inbox_waiting']} waiting in inbox/")
    lines += [
        f"Owner:        {d['owner']}" + (f" (lead agent: {d['lead_agent']})" if d["lead_agent"] else ""),
        f"Agents:       {', '.join(d['agents'])}",
        f"Time zone:    {d['timezone']}",
        f"Quiet hours:  {d['quiet_hours']}" + (" (now: yes, yellow is held)" if d["quiet_now"] else " (now: no)"),
        f"Beacon inbox: {d['beacon_inbox'] or 'not set, so nothing rings'}"
        + ("" if not d["beacon_inbox"] or d["beacon_inbox_writable"] else "  (NOT WRITABLE: nothing can ring)"),
        f"Beacon key:   {'present' if d['beacon_key'] else 'missing (run setup); owner approvals cannot be verified'}",
        f"Bridge:       {_bridge_line(d)}"
        + (f", last looked {d['bridge_last_pass']}" if d["bridge_last_pass"] else ", has not run yet")
        + (f", {d['held_yellow']} yellow held for quiet hours" if d["held_yellow"] else ""),
        f"Last audit:   {d['last_audit'] or 'never'}"
        + (f" ({d['last_audit_issues']} issues)" if d["last_audit_issues"] else ""),
        f"Last backup:  {d['last_backup'] or 'never'}",
    ]
    return "\n".join(lines)


def _bridge_line(d: dict) -> str:
    running = d.get("bridge_running")
    if running is None:
        return "can't tell if running"
    if not running:
        how = ("Start-ScheduledTask -TaskPath \\Switchboard\\ -TaskName 'Switchboard Bridge'" if os.name == "nt"
               else "python switchboard.py bridge")
        return f"NOT RUNNING (start it: {how})"
    pid = f" (pid {d['bridge_pid']}, {d['bridge_python']})" if d.get("bridge_pid") else ""
    return "running" + pid
