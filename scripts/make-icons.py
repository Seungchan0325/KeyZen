"""Render KeyZen icons without third-party packages.

The mark is a flat keycap tile with an enso (the zen brush circle) on it. Shapes are signed distance fields, so every size is rendered from the
same geometry with exact anti-aliasing, and tiny sizes get thicker strokes.

Outputs (repo-relative):
    assets/keyzen.svg          README logo
    assets/keyzen.png          256px PNG
    assets/keyzen.ico          tray/app icon, 16-256px
    assets/keyzen-paused.ico   tray icon while remapping is paused

Usage: python scripts/make-icons.py [--preview PATH]
"""

from __future__ import annotations

import argparse
import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 256)

# Geometry on a 256-unit canvas.
TILE = (8.0, 8.0, 248.0, 248.0, 60.0)  # flat keycap: x0, y0, x1, y1, radius
TILE_SMALL = (0.0, 0.0, 256.0, 256.0, 56.0)  # full bleed at tray sizes
ENSO_CENTER = (128.0, 128.0)
ENSO_RADIUS = 64.0
ENSO_START = math.radians(-28.0)  # stroke starts below the gap at upper right ...
ENSO_SWEEP = math.radians(292.0)  # ... and runs clockwise almost all the way round
ENSO_WIDTH = (30.0, 7.0)  # brush width at start and end
ENSO_DRIFT = 7.0  # the tail curls slightly inward, like a hand-drawn stroke

THEMES = {
    "active": {
        "tile_hi": (0x34, 0x3C, 0x52),
        "tile_lo": (0x1E, 0x24, 0x33),
        "enso_a": (0xF2, 0x5C, 0x3D),
        "enso_b": (0xF5, 0x9E, 0x4C),
    },
    "paused": {
        "tile_hi": (0x52, 0x57, 0x61),
        "tile_lo": (0x3A, 0x3E, 0x46),
        "enso_a": (0x9C, 0xA2, 0xAB),
        "enso_b": (0xB4, 0xB9, 0xC0),
    },
}


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return low if value < low else high if value > high else value


def mix(a: tuple, b: tuple, t: float) -> tuple:
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def sd_round_rect(px: float, py: float, rect: tuple) -> float:
    x0, y0, x1, y1, r = rect
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    qx = abs(px - cx) - (x1 - x0) / 2 + r
    qy = abs(py - cy) - (y1 - y0) / 2 + r
    outside = math.hypot(max(qx, 0.0), max(qy, 0.0))
    return outside + min(max(qx, qy), 0.0) - r


class Geometry:
    """Size-dependent tweaks so the mark survives at 16px."""

    def __init__(self, size: int):
        self.size = size
        self.unit = 256.0 / size  # canvas units per pixel
        small = size <= 24
        self.small = small
        self.tile = TILE_SMALL if small else TILE
        self.center = ENSO_CENTER
        self.radius = ENSO_RADIUS
        self.drift = ENSO_DRIFT if not small else 0.0
        min_width = 2.1 * self.unit if size <= 24 else 1.6 * self.unit
        self.width = tuple(max(w, min_width) for w in ENSO_WIDTH)
        if small:
            self.width = (max(ENSO_WIDTH[0], 2.6 * self.unit), 2.0 * self.unit)
        self.start = ENSO_START
        self.sweep = ENSO_SWEEP if not small else math.radians(288.0)

    def enso_width(self, t: float) -> float:
        # Ease the taper so most of the ring keeps its weight.
        t = t ** 1.6
        return self.width[0] + (self.width[1] - self.width[0]) * t

    def enso_radius(self, t: float) -> float:
        return self.radius - self.drift * t * t

    def sd_enso(self, px: float, py: float) -> tuple[float, float]:
        """Distance to the brush stroke and position along it (0..1)."""
        cx, cy = self.center
        dx, dy = px - cx, py - cy
        angle = (math.atan2(dy, dx) - self.start) % (2 * math.pi)
        best = math.inf
        along = 0.0
        if angle <= self.sweep:
            t = angle / self.sweep
            best = abs(math.hypot(dx, dy) - self.enso_radius(t)) - self.enso_width(t) / 2
            along = t
        for t in (0.0, 1.0):
            theta = self.start + self.sweep * t
            ex = cx + math.cos(theta) * self.enso_radius(t)
            ey = cy + math.sin(theta) * self.enso_radius(t)
            d = math.hypot(px - ex, py - ey) - self.enso_width(t) / 2
            if d < best:
                best, along = d, t
        return best, along


def render(size: int, theme: dict) -> list[tuple[float, float, float, float]]:
    geo = Geometry(size)
    unit = geo.unit
    pixels = []
    for y in range(size):
        for x in range(size):
            px, py = (x + 0.5) * unit, (y + 0.5) * unit
            # premultiplied accumulation
            r = g = b = a = 0.0

            def over(color: tuple, coverage: float) -> None:
                nonlocal r, g, b, a
                if coverage <= 0.0:
                    return
                k = 1.0 - coverage
                r = color[0] * coverage + r * k
                g = color[1] * coverage + g * k
                b = color[2] * coverage + b * k
                a = coverage + a * k

            def cover(distance: float) -> float:
                return clamp(0.5 - distance / unit)

            t = clamp((py - geo.tile[1]) / (geo.tile[3] - geo.tile[1]))
            tile = cover(sd_round_rect(px, py, geo.tile))
            over(mix(theme["tile_hi"], theme["tile_lo"], t), tile)

            enso_d, along = geo.sd_enso(px, py)
            over(mix(theme["enso_a"], theme["enso_b"], along), cover(enso_d))

            if a > 0:
                pixels.append((r / a, g / a, b / a, a))
            else:
                pixels.append((0.0, 0.0, 0.0, 0.0))
    return pixels


def to_rgba_bytes(pixels: list, size: int) -> list[bytes]:
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            r, g, b, a = pixels[y * size + x]
            row += bytes((round(r), round(g), round(b), round(a * 255)))
        rows.append(bytes(row))
    return rows


def png_bytes(rows: list[bytes], width: int, height: int) -> bytes:
    raw = b"".join(b"\x00" + row for row in rows)

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def dib_bytes(rows: list[bytes], size: int) -> bytes:
    """32-bit BGRA DIB with an empty AND mask, the classic ICO frame format."""
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    xor = bytearray()
    for row in reversed(rows):
        for i in range(0, len(row), 4):
            r, g, b, a = row[i : i + 4]
            xor += bytes((b, g, r, a))
    mask_stride = ((size + 31) // 32) * 4
    return header + bytes(xor) + bytes(mask_stride * size)


def ico_bytes(frames: list[tuple[int, bytes]]) -> bytes:
    out = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = b""
    for size, data in frames:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + entries + b"".join(data for _, data in frames)


def build_ico(theme: dict) -> tuple[bytes, dict[int, list[bytes]]]:
    frames = []
    rendered = {}
    for size in ICO_SIZES:
        rows = to_rgba_bytes(render(size, theme), size)
        rendered[size] = rows
        data = png_bytes(rows, size, size) if size >= 256 else dib_bytes(rows, size)
        frames.append((size, data))
    return ico_bytes(frames), rendered


def hex_color(color: tuple) -> str:
    return "#" + "".join(f"{round(c):02X}" for c in color)


def svg_text(theme: dict) -> str:
    geo = Geometry(256)
    cx, cy = geo.center
    steps = 96
    outer, inner = [], []
    for i in range(steps + 1):
        t = i / steps
        theta = geo.start + geo.sweep * t
        half = geo.enso_width(t) / 2
        cos, sin = math.cos(theta), math.sin(theta)
        radius = geo.enso_radius(t)
        outer.append((cx + cos * (radius + half), cy + sin * (radius + half)))
        inner.append((cx + cos * (radius - half), cy + sin * (radius - half)))
    w0, w1 = geo.enso_width(0) / 2, geo.enso_width(1) / 2
    pts = lambda seq: " ".join(f"{x:.2f},{y:.2f}" for x, y in seq)  # noqa: E731
    end = geo.start + geo.sweep
    path = (
        f"M{pts(outer[:1])} L{pts(outer[1:])} "
        f"A{w1:.2f},{w1:.2f} 0 0 1 {pts(inner[-1:])} "
        f"L{pts(list(reversed(inner))[1:])} "
        f"A{w0:.2f},{w0:.2f} 0 0 1 {pts(outer[:1])} Z"
    )
    tx0, ty0, tx1, ty1, tr = geo.tile
    sx, sy = cx + math.cos(geo.start) * geo.radius, cy + math.sin(geo.start) * geo.radius
    ex, ey = cx + math.cos(end) * geo.enso_radius(1), cy + math.sin(end) * geo.enso_radius(1)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256" role="img" aria-label="KeyZen">
  <title>KeyZen</title>
  <defs>
    <linearGradient id="tile" x1="0" y1="{ty0}" x2="0" y2="{ty1}" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="{hex_color(theme['tile_hi'])}"/>
      <stop offset="1" stop-color="{hex_color(theme['tile_lo'])}"/>
    </linearGradient>
    <linearGradient id="enso" x1="{sx:.2f}" y1="{sy:.2f}" x2="{ex:.2f}" y2="{ey:.2f}" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="{hex_color(theme['enso_a'])}"/>
      <stop offset="1" stop-color="{hex_color(theme['enso_b'])}"/>
    </linearGradient>
  </defs>
  <rect x="{tx0}" y="{ty0}" width="{tx1 - tx0}" height="{ty1 - ty0}" rx="{tr}" fill="url(#tile)"/>
  <path d="{path}" fill="url(#enso)"/>
</svg>
"""


def preview(path: Path, renders: dict[str, dict[int, list[bytes]]]) -> None:
    """Contact sheet: each size magnified 4x on light and dark taskbar colors."""
    scale = 4
    pad = 12
    backgrounds = [(0xF3, 0xF3, 0xF3), (0x20, 0x20, 0x20)]
    sizes = [s for s in ICO_SIZES if s <= 64] + [128]
    width = pad + sum(s * scale + pad for s in sizes)
    height = pad + len(renders) * len(backgrounds) * (128 * scale // 2 + pad)
    row_h = 128 * scale // 2
    canvas = [[(0, 0, 0)] * width for _ in range(height)]
    y0 = pad
    for theme in renders.values():
        for bg in backgrounds:
            for y in range(y0 - pad // 2, min(height, y0 + row_h + pad // 2)):
                canvas[y] = [bg] * width
            x0 = pad
            for size in sizes:
                rows = theme[size]
                s = scale if size <= 64 else scale // 2
                for y in range(size):
                    for x in range(size):
                        r, g, b, a = rows[y][4 * x : 4 * x + 4]
                        a /= 255
                        color = tuple(round(c * a + k * (1 - a)) for c, k in zip((r, g, b), bg))
                        for yy in range(s):
                            line = canvas[y0 + y * s + yy]
                            for xx in range(s):
                                line[x0 + x * s + xx] = color
                x0 += size * scale + pad
            y0 += row_h + pad
    rows = [b"".join(bytes((*c, 255)) for c in line) for line in canvas]
    path.write_bytes(png_bytes(rows, width, height))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--preview", type=Path, help="write a magnified contact sheet PNG")
    args = parser.parse_args()

    ASSETS.mkdir(exist_ok=True)
    renders = {}
    for name, theme in THEMES.items():
        ico, rendered = build_ico(theme)
        suffix = "" if name == "active" else f"-{name}"
        (ASSETS / f"keyzen{suffix}.ico").write_bytes(ico)
        if args.preview:
            rendered[128] = to_rgba_bytes(render(128, theme), 128)
        renders[name] = rendered
    (ASSETS / "keyzen.png").write_bytes(png_bytes(renders["active"][256], 256, 256))
    (ASSETS / "keyzen.svg").write_text(svg_text(THEMES["active"]), encoding="utf-8")
    if args.preview:
        preview(args.preview, renders)
    print("wrote", ", ".join(sorted(p.name for p in ASSETS.iterdir())))


if __name__ == "__main__":
    main()
