"""Display detection and window tiling.

Coordinates returned are in AX (Accessibility) space: top-left origin anchored
at the primary display's top-left, y growing downward. This matches what the
Swift AX helper expects when calling AXUIElementSetAttributeValue with
kAXPositionAttribute.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass

from shiny_hunter.config import HuntConfig, WindowRect

_JXA_DETECT_DISPLAYS = """
ObjC.import('AppKit');
const screens = $.NSScreen.screens;
const main = $.NSScreen.mainScreen;
const mainHeight = main.frame.size.height;
const out = [];
for (let i = 0; i < screens.count; i++) {
    const s = screens.objectAtIndex(i);
    const f = s.frame;
    const isMain = s.isEqual(main);
    const axY = mainHeight - f.origin.y - f.size.height;
    out.push({
        x: f.origin.x,
        y: axY,
        w: f.size.width,
        h: f.size.height,
        main: isMain,
        name: ObjC.unwrap(s.localizedName) || 'unknown'
    });
}
JSON.stringify(out);
"""


@dataclass(frozen=True)
class Display:
    name: str
    x: int
    y: int
    w: int
    h: int
    is_main: bool


def detect_displays() -> list[Display]:
    out = subprocess.check_output(
        ["osascript", "-l", "JavaScript", "-e", _JXA_DETECT_DISPLAYS],
        text=True,
    )
    raw = json.loads(out.strip())
    return [
        Display(
            name=d.get("name", "unknown"),
            x=int(d["x"]),
            y=int(d["y"]),
            w=int(d["w"]),
            h=int(d["h"]),
            is_main=bool(d["main"]),
        )
        for d in raw
    ]


def _tile_display(display: Display, count: int) -> list[WindowRect]:
    if count <= 0:
        return []
    cols = 2 if count >= 2 else 1
    rows = (count + cols - 1) // cols
    cw = display.w // cols
    ch = display.h // rows
    rects = []
    for r in range(rows):
        for c in range(cols):
            if len(rects) >= count:
                break
            rects.append(
                WindowRect(
                    x=display.x + c * cw,
                    y=display.y + r * ch,
                    w=cw,
                    h=ch,
                )
            )
    return rects


def compute_layout(hunt: HuntConfig) -> list[WindowRect]:
    """Return per-instance window rects. Honors hunt.layout_override if set,
    otherwise auto-tiles across non-main displays (falling back to all
    displays if there is no external attached)."""
    if hunt.layout_override is not None:
        if len(hunt.layout_override) != hunt.instances:
            raise ValueError(
                f"layout override has {len(hunt.layout_override)} rects "
                f"but {hunt.instances} instances requested"
            )
        return list(hunt.layout_override)

    displays = detect_displays()
    if not displays:
        raise RuntimeError("no displays detected")

    targets = [d for d in displays if not d.is_main] or displays
    n = hunt.instances
    per = n // len(targets)
    extra = n % len(targets)

    rects: list[WindowRect] = []
    for i, d in enumerate(targets):
        rects.extend(_tile_display(d, per + (1 if i < extra else 0)))
    return rects[:n]
