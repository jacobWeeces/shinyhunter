"""Spawn isolated mGBA instances.

Per-instance isolation strategy: direct-exec mGBA's binary inside the .app
bundle (NOT `open -n`, which strips env vars) with XDG_CONFIG_HOME pointing
to a per-instance config directory. mGBA picks up qt.ini, savestate path,
fast-forward ratio, and audio mute from there.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from shiny_hunter.config import HuntConfig, WindowRect

DEFAULT_MGBA_BIN = "/Applications/mGBA.app/Contents/MacOS/mGBA"
RUNS_ROOT = Path.home() / "shiny-hunter" / "runs"
HELPER_CACHE = Path.home() / ".cache" / "shiny-hunter"


@dataclass
class InstanceHandle:
    instance_id: int
    proc: subprocess.Popen
    instance_dir: Path
    config_dir: Path
    rect: WindowRect


def mgba_binary() -> str:
    return os.environ.get("SHINY_HUNTER_MGBA_BIN", DEFAULT_MGBA_BIN)


def hunt_lua_path() -> Path:
    """Locate scripts/hunt.lua relative to the repo or installed package.
    The script lives at <repo>/scripts/hunt.lua during dev; during pip/uv
    install it is not packaged (deliberately, since uv-managed projects run
    from the source tree)."""
    here = Path(__file__).resolve().parent
    for candidate in (here.parent.parent / "scripts" / "hunt.lua",
                      here.parent / "scripts" / "hunt.lua"):
        if candidate.exists():
            return candidate
    raise FileNotFoundError("hunt.lua not found; expected at <repo>/scripts/hunt.lua")


def ensure_position_helper() -> Path:
    """Compile the Swift AX helper on first run, cache the binary."""
    HELPER_CACHE.mkdir(parents=True, exist_ok=True)
    binary = HELPER_CACHE / "position-window"
    src_ref = resources.files("shiny_hunter.helpers") / "position_window.swift"
    with resources.as_file(src_ref) as src_path:
        if binary.exists() and binary.stat().st_mtime >= src_path.stat().st_mtime:
            return binary
        subprocess.run(
            ["swiftc", "-O", str(src_path), "-o", str(binary)],
            check=True,
        )
    return binary


def render_qt_ini(rect: WindowRect, savestate_dir: Path, ff_ratio: float) -> str:
    """Pre-write Qt config for the instance. Keys verified against mGBA
    src/platform/qt/ConfigController.cpp + Window.cpp."""
    return (
        "[General]\n"
        f"windowPos=@Point({rect.x} {rect.y})\n"
        f"fastForwardRatio={ff_ratio}\n"
        "audioSync=false\n"
        "videoSync=false\n"
        "mute=true\n"
        "frameskip=0\n"
        f"savestatePath={savestate_dir}\n"
    )


def setup_instance_dir(
    runid: str,
    instance_id: int,
    hunt: HuntConfig,
    rect: WindowRect,
) -> tuple[Path, Path, Path]:
    """Create directories, copy savestate to slot 1, write qt.ini.
    Returns (instance_dir, config_dir, slot1_path)."""
    instance_dir = RUNS_ROOT / runid / f"instance-{instance_id}"
    config_dir = instance_dir / "xdg"  # XDG_CONFIG_HOME -> mGBA reads xdg/mGBA/qt.ini
    states_dir = instance_dir / "states"
    qt_dir = config_dir / "mGBA"

    for d in (instance_dir, states_dir, qt_dir):
        d.mkdir(parents=True, exist_ok=True)

    rom_stem = hunt.rom_path.stem
    slot1 = states_dir / f"{rom_stem}.ss1"
    shutil.copyfile(hunt.savestate_path, slot1)

    qt_ini = qt_dir / "qt.ini"
    qt_ini.write_text(render_qt_ini(rect, states_dir, hunt.fast_forward_ratio))

    return instance_dir, config_dir, slot1


def spawn_instance(
    runid: str,
    instance_id: int,
    hunt: HuntConfig,
    rect: WindowRect,
) -> InstanceHandle:
    instance_dir, config_dir, _slot1 = setup_instance_dir(runid, instance_id, hunt, rect)

    env = os.environ.copy()
    env["XDG_CONFIG_HOME"] = str(config_dir)
    env["SHINY_INSTANCE_ID"] = str(instance_id)
    env["SHINY_INSTANCE_DIR"] = str(instance_dir)
    env["SHINY_GAME"] = hunt.game

    log_file = (instance_dir / "mgba.log").open("w")

    cmd = [
        mgba_binary(),
        "--script", str(hunt_lua_path()),
        "-f",  # start in fast-forward mode (uses fastForwardRatio from qt.ini)
        str(hunt.rom_path),
    ]
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )

    return InstanceHandle(
        instance_id=instance_id,
        proc=proc,
        instance_dir=instance_dir,
        config_dir=config_dir,
        rect=rect,
    )


def position_window(helper: Path, pid: int, rect: WindowRect) -> None:
    subprocess.Popen(
        [str(helper), str(pid), str(rect.x), str(rect.y), str(rect.w), str(rect.h)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def launch_all(
    runid: str,
    hunt: HuntConfig,
    layout: list[WindowRect],
) -> list[InstanceHandle]:
    if len(layout) != hunt.instances:
        raise ValueError(f"layout has {len(layout)} rects; need {hunt.instances}")

    helper = ensure_position_helper()

    handles: list[InstanceHandle] = []
    for i in range(hunt.instances):
        h = spawn_instance(runid, i, hunt, layout[i])
        handles.append(h)
        # Stagger ~50ms so 8 mGBA processes don't fight for filesystem/AX
        # initialization simultaneously.
        time.sleep(0.05)

    # Fire AX position for every instance in parallel; helper polls until window appears.
    for h in handles:
        position_window(helper, h.proc.pid, h.rect)

    print(f"launched {len(handles)} instances under run {runid}", file=sys.stderr)
    return handles


def terminate_all(handles: list[InstanceHandle], except_id: int | None = None) -> None:
    import signal
    for h in handles:
        if h.instance_id == except_id:
            continue
        if h.proc.poll() is None:
            try:
                h.proc.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass
