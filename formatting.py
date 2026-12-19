"""Pure helpers: number formatting and the block-character graph rasteriser."""

from __future__ import annotations

import math

BLOCKS_UNICODE = " ▁▂▃▄▅▆▇█"
BLOCKS_ASCII = " .:-=+*#@"

_BYTE_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def human_bytes(num: float, precision: int = 1) -> str:
    value = float(num)
    for unit in _BYTE_UNITS:
        if abs(value) < 1024.0 or unit == _BYTE_UNITS[-1]:
            return f"{int(value)} B" if unit == "B" else f"{value:.{precision}f} {unit}"
        value /= 1024.0
    return ""  # pragma: no cover


def human_rate(num: float) -> str:
    return f"{human_bytes(num)}/s"


def human_freq(mhz: float | None) -> str:
    if mhz is None:
        return "n/a"
    return f"{mhz / 1000:.2f} GHz" if mhz >= 1000 else f"{mhz:.0f} MHz"


def human_percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}%"


def human_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    days, rest = divmod(total, 86_400)
    hours, rest = divmod(rest, 3_600)
    minutes, secs = divmod(rest, 60)
    clock = f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{days}d {clock}" if days else clock


def truncate(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    return "…" if width == 1 else text[: width - 1] + "…"


def render_area(values, width: int, height: int, ceiling: float, blocks: str = BLOCKS_UNICODE):
    """Rasterise ``values`` into ``height`` strings of ``width`` characters.

    The newest sample sits at the right edge. Every cell has eight vertical
    levels, so a 10-row graph resolves 80 distinct heights. Missing history
    (fewer samples than columns) is left blank.
    """
    if width <= 0 or height <= 0:
        return []
    ceiling = ceiling if ceiling > 0 else 1.0
    window = list(values)[-width:]
    levels = [None] * (width - len(window))
    for value in window:
        ratio = clamp(value / ceiling, 0.0, 1.0)
        levels.append(int(math.ceil(ratio * height * 8 - 1e-9)))
    rows = []
    for row in range(height):
        base = (height - 1 - row) * 8
        rows.append(
            "".join(" " if lv is None else blocks[int(clamp(lv - base, 0, 8))] for lv in levels)
        )
    return rows
