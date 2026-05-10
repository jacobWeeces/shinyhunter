"""Polling-based event watcher and respawn coordinator.

Watches each instance's events.log (line-append), heartbeat (mtime + content),
and found.txt (existence). On shiny: ntfy push + macOS notification + SIGTERM
all other instances + write winner.json + clean exit.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from shiny_hunter.config import HuntConfig
from shiny_hunter.launcher import (
    InstanceHandle,
    spawn_instance,
    position_window,
    ensure_position_helper,
    terminate_all,
)

POLL_INTERVAL_S = 0.25
HEARTBEAT_STALE_S = 5.0
MAX_RESPAWNS = 3
NTFY_URL = "https://ntfy.sh"


@dataclass
class InstanceState:
    handle: InstanceHandle
    events_offset: int = 0
    last_heartbeat_s: float = 0.0
    encounters: int = 0
    respawns: int = 0
    dead: bool = False
    given_up: bool = False


@dataclass
class MonitorState:
    runid: str
    hunt: HuntConfig
    started_at: float
    run_dir: Path
    instances: dict[int, InstanceState] = field(default_factory=dict)
    encounter_times: deque[float] = field(default_factory=lambda: deque(maxlen=2000))
    shiny_found: bool = False


def ntfy_topic() -> str | None:
    return os.environ.get("SHINY_HUNTER_NTFY_TOPIC")


def push_ntfy(topic: str, title: str, message: str) -> None:
    try:
        httpx.post(
            f"{NTFY_URL}/{topic}",
            content=message.encode(),
            headers={"Title": title, "Priority": "max", "Tags": "sparkles"},
            timeout=5.0,
        )
    except httpx.HTTPError as e:
        print(f"ntfy push failed: {e}")


def macos_notify(title: str, message: str) -> None:
    script = f'display notification "{message}" with title "{title}" sound name "Glass"'
    subprocess.Popen(["osascript", "-e", script])


def write_status(state: MonitorState) -> None:
    now = time.time()
    cutoff = now - 60
    while state.encounter_times and state.encounter_times[0] < cutoff:
        state.encounter_times.popleft()
    rate_per_min = len(state.encounter_times)

    total = sum(s.encounters for s in state.instances.values())
    snapshot = {
        "runid": state.runid,
        "hunt": state.hunt.name,
        "started_at": state.started_at,
        "uptime_s": now - state.started_at,
        "total_encounters": total,
        "encounters_per_min": rate_per_min,
        "instances": [
            {
                "id": iid,
                "pid": s.handle.proc.pid,
                "encounters": s.encounters,
                "last_heartbeat_s": s.last_heartbeat_s,
                "heartbeat_age_s": now - s.last_heartbeat_s if s.last_heartbeat_s else None,
                "dead": s.dead,
                "given_up": s.given_up,
                "respawns": s.respawns,
            }
            for iid, s in sorted(state.instances.items())
        ],
    }
    (state.run_dir / "status.json").write_text(json.dumps(snapshot, indent=2))


def write_winner(state: MonitorState, instance_id: int, payload: dict) -> None:
    summary = {
        "runid": state.runid,
        "hunt": state.hunt.name,
        "winning_instance": instance_id,
        "shiny": payload,
        "duration_s": time.time() - state.started_at,
        "total_encounters": sum(s.encounters for s in state.instances.values()),
    }
    (state.run_dir / "winner.json").write_text(json.dumps(summary, indent=2))


def parse_found(text: str) -> dict | None:
    parts = text.strip().split()
    if len(parts) >= 4 and parts[0] == "SHINY":
        return {"pid": parts[1], "otid": parts[2], "ts": int(parts[3])}
    return None


def handle_event_line(line: str, inst: InstanceState, state: MonitorState) -> None:
    parts = line.strip().split()
    if not parts:
        return
    kind = parts[0]
    if kind == "encounter":
        inst.encounters += 1
        state.encounter_times.append(time.time())
    elif kind == "STUCK":
        print(f"instance {inst.handle.instance_id}: STUCK")
        inst.dead = True
    # BOOT and unknown lines are informational.


def consume_new_events(inst: InstanceState, state: MonitorState) -> None:
    path = inst.handle.instance_dir / "events.log"
    if not path.exists():
        return
    try:
        with path.open("rb") as f:
            f.seek(inst.events_offset)
            chunk = f.read()
            inst.events_offset += len(chunk)
    except OSError:
        return
    if not chunk:
        return
    for line in chunk.decode("utf-8", errors="replace").splitlines():
        handle_event_line(line, inst, state)


def refresh_heartbeat(inst: InstanceState) -> None:
    path = inst.handle.instance_dir / "heartbeat"
    try:
        ts = int(path.read_text().strip())
        inst.last_heartbeat_s = float(ts)
    except (OSError, ValueError):
        pass


def check_shiny(inst: InstanceState) -> dict | None:
    path = inst.handle.instance_dir / "found.txt"
    if not path.exists():
        return None
    try:
        return parse_found(path.read_text())
    except OSError:
        return None


def respawn(inst: InstanceState, state: MonitorState) -> None:
    if inst.respawns >= MAX_RESPAWNS:
        inst.given_up = True
        print(f"instance {inst.handle.instance_id}: gave up after {MAX_RESPAWNS} respawns")
        return

    print(f"instance {inst.handle.instance_id}: respawning ({inst.respawns + 1}/{MAX_RESPAWNS})")
    if inst.handle.proc.poll() is None:
        try:
            inst.handle.proc.terminate()
            inst.handle.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            inst.handle.proc.kill()
        except ProcessLookupError:
            pass

    # Wipe stateful files; preserve mgba.log for forensics.
    for fname in ("events.log", "heartbeat", "found.txt"):
        p = inst.handle.instance_dir / fname
        if p.exists():
            p.unlink()

    new_handle = spawn_instance(state.runid, inst.handle.instance_id, state.hunt, inst.handle.rect)
    inst.handle = new_handle
    inst.events_offset = 0
    inst.last_heartbeat_s = time.time()  # grace period before next staleness check
    inst.dead = False
    inst.respawns += 1

    helper = ensure_position_helper()
    position_window(helper, new_handle.proc.pid, new_handle.rect)


def on_shiny(inst: InstanceState, payload: dict, state: MonitorState) -> None:
    state.shiny_found = True
    iid = inst.handle.instance_id
    total = sum(s.encounters for s in state.instances.values())
    duration = time.time() - state.started_at

    title = f"SHINY {state.hunt.name}"
    msg = (
        f"PID={payload['pid']} OTID={payload['otid']} "
        f"instance={iid} encounters={total} duration={duration:.0f}s"
    )

    topic = ntfy_topic()
    if topic:
        push_ntfy(topic, title, msg)
    else:
        print("WARNING: SHINY_HUNTER_NTFY_TOPIC not set; skipping ntfy push")
    macos_notify(title, msg)

    write_winner(state, iid, payload)

    handles = [s.handle for s in state.instances.values()]
    terminate_all(handles, except_id=iid)
    print(f"\n*** SHINY found by instance {iid}: {msg} ***")


def poll_once(state: MonitorState) -> None:
    now = time.time()

    for inst in state.instances.values():
        if state.shiny_found or inst.given_up:
            continue

        consume_new_events(inst, state)
        refresh_heartbeat(inst)

        shiny = check_shiny(inst)
        if shiny is not None:
            on_shiny(inst, shiny, state)
            return

        # Process death detection
        proc_dead = inst.handle.proc.poll() is not None
        hb_stale = (
            inst.last_heartbeat_s > 0 and (now - inst.last_heartbeat_s) > HEARTBEAT_STALE_S
        )
        if proc_dead or hb_stale or inst.dead:
            inst.dead = True
            respawn(inst, state)


def monitor_loop(runid: str, hunt: HuntConfig, handles: list[InstanceHandle]) -> int:
    run_dir = handles[0].instance_dir.parent
    state = MonitorState(
        runid=runid,
        hunt=hunt,
        started_at=time.time(),
        run_dir=run_dir,
        instances={h.instance_id: InstanceState(handle=h, last_heartbeat_s=time.time())
                   for h in handles},
    )

    last_status_write = 0.0
    try:
        while not state.shiny_found:
            poll_once(state)
            if time.time() - last_status_write > 1.0:
                write_status(state)
                last_status_write = time.time()
            if all(s.given_up for s in state.instances.values()):
                print("all instances gave up; exiting")
                return 2
            time.sleep(POLL_INTERVAL_S)
        write_status(state)
        return 0
    except KeyboardInterrupt:
        print("\ninterrupted; terminating instances")
        terminate_all([s.handle for s in state.instances.values()])
        return 130
