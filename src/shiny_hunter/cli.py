"""shiny-hunter CLI: start | stop | status."""

from __future__ import annotations

import json
import os
import secrets
import signal
import time
from dataclasses import replace
from pathlib import Path

import typer
from rich.console import Console
from rich.live import Live
from rich.table import Table

from shiny_hunter.config import HuntConfig, load_hunt
from shiny_hunter.launcher import RUNS_ROOT, launch_all
from shiny_hunter.layout import compute_layout
from shiny_hunter.monitor import monitor_loop

app = typer.Typer(add_completion=False, no_args_is_help=True)
console = Console()

CURRENT_RUN_FILE = Path.home() / "shiny-hunter" / "current_run"


def generate_runid() -> str:
    return f"{int(time.time())}-{secrets.token_hex(3)}"


def find_hunt_file(hunt_name: str) -> Path:
    candidates = [
        Path("hunts") / f"{hunt_name}.toml",
        Path(hunt_name),
        Path(hunt_name + ".toml"),
    ]
    for c in candidates:
        if c.exists():
            return c
    raise typer.BadParameter(f"hunt {hunt_name!r} not found in hunts/")


@app.command()
def start(
    hunt_name: str = typer.Argument(..., help="Hunt name (looks up hunts/<name>.toml)"),
    instances: int = typer.Option(8, "--instances", "-n", help="Number of mGBA instances"),
) -> None:
    """Launch a parallel shiny hunt."""
    hunt_path = find_hunt_file(hunt_name)
    hunt: HuntConfig = load_hunt(hunt_path)
    if instances != hunt.instances:
        hunt = replace(hunt, instances=instances)

    if not hunt.rom_path.exists():
        raise typer.BadParameter(f"ROM not found: {hunt.rom_path}")
    if not hunt.savestate_path.exists():
        raise typer.BadParameter(f"Savestate not found: {hunt.savestate_path}")

    if not os.environ.get("SHINY_HUNTER_NTFY_TOPIC"):
        console.print(
            "[yellow]warning:[/] SHINY_HUNTER_NTFY_TOPIC not set; "
            "shiny pushes will be skipped (macOS notification still fires)"
        )

    runid = generate_runid()
    layout = compute_layout(hunt)
    console.print(
        f"[cyan]starting[/] hunt={hunt.name} runid={runid} "
        f"instances={hunt.instances} ff={hunt.fast_forward_ratio}x"
    )

    handles = launch_all(runid, hunt, layout)
    CURRENT_RUN_FILE.parent.mkdir(parents=True, exist_ok=True)
    CURRENT_RUN_FILE.write_text(runid)

    rc = monitor_loop(runid, hunt, handles)
    raise typer.Exit(code=rc)


@app.command()
def stop() -> None:
    """SIGTERM all instances of the current run."""
    if not CURRENT_RUN_FILE.exists():
        console.print("[yellow]no current run[/]")
        raise typer.Exit(code=1)
    runid = CURRENT_RUN_FILE.read_text().strip()
    run_dir = RUNS_ROOT / runid
    if not run_dir.exists():
        console.print(f"[yellow]run dir missing: {run_dir}[/]")
        raise typer.Exit(code=1)

    status_file = run_dir / "status.json"
    if not status_file.exists():
        console.print(f"[yellow]no status.json under {run_dir}[/]")
        raise typer.Exit(code=1)

    snapshot = json.loads(status_file.read_text())
    pids = [inst["pid"] for inst in snapshot["instances"]]
    killed = 0
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            killed += 1
        except ProcessLookupError:
            pass
    console.print(f"sent SIGTERM to {killed}/{len(pids)} instances of run {runid}")


def _render_status(snapshot: dict) -> Table:
    t = Table(title=f"shiny-hunter run {snapshot['runid']} ({snapshot['hunt']})")
    t.add_column("inst", justify="right")
    t.add_column("pid", justify="right")
    t.add_column("encounters", justify="right")
    t.add_column("hb age (s)", justify="right")
    t.add_column("respawns", justify="right")
    t.add_column("state")

    for inst in snapshot["instances"]:
        if inst["given_up"]:
            state = "[red]given up[/]"
        elif inst["dead"]:
            state = "[yellow]dead[/]"
        else:
            state = "[green]up[/]"
        age = inst["heartbeat_age_s"]
        age_str = f"{age:.1f}" if age is not None else "—"
        t.add_row(
            str(inst["id"]),
            str(inst["pid"]),
            str(inst["encounters"]),
            age_str,
            str(inst["respawns"]),
            state,
        )

    t.caption = (
        f"uptime={snapshot['uptime_s']:.0f}s "
        f"total={snapshot['total_encounters']} "
        f"rate={snapshot['encounters_per_min']}/min"
    )
    return t


@app.command()
def status(
    follow: bool = typer.Option(True, "--follow/--once", help="Live-update vs single snapshot"),
) -> None:
    """Show live encounter rate and per-instance heartbeat freshness."""
    if not CURRENT_RUN_FILE.exists():
        console.print("[yellow]no current run[/]")
        raise typer.Exit(code=1)
    runid = CURRENT_RUN_FILE.read_text().strip()
    status_file = RUNS_ROOT / runid / "status.json"

    def read_snap() -> dict | None:
        if not status_file.exists():
            return None
        try:
            return json.loads(status_file.read_text())
        except (OSError, json.JSONDecodeError):
            return None

    if not follow:
        snap = read_snap()
        if snap is None:
            console.print("[yellow]status not yet available[/]")
            raise typer.Exit(code=1)
        console.print(_render_status(snap))
        return

    with Live(console=console, refresh_per_second=2) as live:
        while True:
            snap = read_snap()
            if snap is not None:
                live.update(_render_status(snap))
            time.sleep(0.5)


if __name__ == "__main__":
    app()
