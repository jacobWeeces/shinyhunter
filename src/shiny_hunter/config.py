"""Game-specific RAM offsets, Pokemon struct constants, and hunt config loading.

Offsets are for USA/English ROMs. PID and OTID at struct offsets 0x00/0x04 are
unencrypted in Gen 3, so shiny detection needs no decryption key.

Sources: pret/pokeemerald, pret/pokeruby, pret/pokefirered decomps;
datacrystal.tcrf.net RAM maps; bulbapedia Gen 3 data structure docs.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

GameId = Literal["emerald", "ruby", "sapphire", "firered", "leafgreen"]


@dataclass(frozen=True)
class GameOffsets:
    g_enemy_party: int
    g_battle_type_flags: int


GAME_OFFSETS: dict[GameId, GameOffsets] = {
    "emerald": GameOffsets(
        g_enemy_party=0x02024744,
        g_battle_type_flags=0x02022FEC,
    ),
    "ruby": GameOffsets(
        g_enemy_party=0x030045C0,
        g_battle_type_flags=0x020239F8,
    ),
    "sapphire": GameOffsets(
        g_enemy_party=0x030045C0,
        g_battle_type_flags=0x020239F8,
    ),
    "firered": GameOffsets(
        g_enemy_party=0x0202402C,
        g_battle_type_flags=0x02022B4C,
    ),
    "leafgreen": GameOffsets(
        g_enemy_party=0x0202402C,
        g_battle_type_flags=0x02022B4C,
    ),
}

PARTY_ENTRY_SIZE = 100
POKEMON_PID_OFFSET = 0x00
POKEMON_OTID_OFFSET = 0x04
SHINY_THRESHOLD = 8

GBA_KEY = {
    "A": 1 << 0,
    "B": 1 << 1,
    "SELECT": 1 << 2,
    "START": 1 << 3,
    "RIGHT": 1 << 4,
    "LEFT": 1 << 5,
    "UP": 1 << 6,
    "DOWN": 1 << 7,
    "R": 1 << 8,
    "L": 1 << 9,
}


@dataclass(frozen=True)
class WindowRect:
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True)
class HuntConfig:
    name: str
    game: GameId
    rom_path: Path
    savestate_path: Path
    target_species: str | None
    fast_forward_ratio: float
    instances: int
    layout_override: list[WindowRect] | None
    ntfy_topic: str | None

    @property
    def offsets(self) -> GameOffsets:
        return GAME_OFFSETS[self.game]


def load_hunt(path: Path) -> HuntConfig:
    """Load a hunt TOML file. Schema:

    name = "ralts-emerald-route102"
    game = "emerald"
    rom = "~/roms/emerald.gba"
    savestate = "states/route102-ralts.ss1"
    target_species = "Ralts"        # informational only; detection is shiny-flag based
    fast_forward_ratio = 16.0
    instances = 8
    ntfy_topic = "..."               # optional override; env SHINY_HUNTER_NTFY_TOPIC wins if unset

    [[layout]]                        # optional; if absent, layout.py auto-tiles
    x = 0
    y = 0
    w = 480
    h = 320
    """
    with path.open("rb") as f:
        raw = tomllib.load(f)

    if raw["game"] not in GAME_OFFSETS:
        raise ValueError(f"unknown game {raw['game']!r}; valid: {list(GAME_OFFSETS)}")

    layout_raw = raw.get("layout")
    layout = (
        [WindowRect(x=r["x"], y=r["y"], w=r["w"], h=r["h"]) for r in layout_raw]
        if layout_raw
        else None
    )

    return HuntConfig(
        name=raw["name"],
        game=raw["game"],
        rom_path=Path(raw["rom"]).expanduser(),
        savestate_path=(path.parent / raw["savestate"]).resolve()
        if not Path(raw["savestate"]).is_absolute()
        else Path(raw["savestate"]).expanduser(),
        target_species=raw.get("target_species"),
        fast_forward_ratio=float(raw.get("fast_forward_ratio", 16.0)),
        instances=int(raw.get("instances", 8)),
        layout_override=layout,
        ntfy_topic=raw.get("ntfy_topic"),
    )
