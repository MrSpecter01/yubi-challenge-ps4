"""PNG chart generation with matplotlib and pure-stdlib zlib/PNG fallback (WS6.4)."""

from __future__ import annotations

import importlib
import struct
import zlib
from collections.abc import Sequence
from pathlib import Path

from vaudit.monitor.aggregates import DailyAggregate, rollup_aggregates
from vaudit.report._queries import BenchHeadline, SummaryMetrics

_RGB = tuple[int, int, int]

_WHITE: _RGB = (255, 255, 255)
_SLATE_900: _RGB = (15, 23, 42)
_SLATE_600: _RGB = (71, 85, 105)
_GRID: _RGB = (226, 232, 240)
_AXIS: _RGB = (51, 65, 85)

_VERDICT_COLORS: dict[str, _RGB] = {
    "pass": (16, 185, 129),
    "pass_with_findings": (245, 158, 11),
    "needs_review": (249, 115, 22),
    "fail": (239, 68, 68),
}

_SERIES_COLORS: tuple[_RGB, ...] = (
    (59, 130, 246),   # blue
    (16, 185, 129),   # emerald
    (239, 68, 68),    # red
    (139, 92, 246),   # violet
    (245, 158, 11),   # amber
)

# Minimal 5x7 uppercase/numeric bitmap glyphs for crisp offline PNG labels.
_FONT_5X7: dict[str, tuple[int, ...]] = {
    " ": (0, 0, 0, 0, 0, 0, 0),
    "-": (0, 0, 0, 31, 0, 0, 0),
    "_": (0, 0, 0, 0, 0, 0, 31),
    ".": (0, 0, 0, 0, 0, 12, 12),
    ":": (0, 12, 12, 0, 12, 12, 0),
    "%": (25, 26, 4, 8, 11, 19, 0),
    "/": (1, 2, 4, 8, 16, 0, 0),
    "(": (4, 8, 16, 16, 16, 8, 4),
    ")": (4, 2, 1, 1, 1, 2, 4),
    "0": (14, 17, 19, 21, 25, 17, 14),
    "1": (4, 12, 4, 4, 4, 4, 14),
    "2": (14, 17, 1, 6, 8, 16, 31),
    "3": (30, 1, 1, 14, 1, 1, 30),
    "4": (2, 6, 10, 18, 31, 2, 2),
    "5": (31, 16, 30, 1, 1, 17, 14),
    "6": (6, 8, 16, 30, 17, 17, 14),
    "7": (31, 1, 2, 4, 8, 8, 8),
    "8": (14, 17, 17, 14, 17, 17, 14),
    "9": (14, 17, 17, 15, 1, 2, 12),
    "A": (14, 17, 17, 31, 17, 17, 17),
    "B": (30, 17, 17, 30, 17, 17, 30),
    "C": (14, 17, 16, 16, 16, 17, 14),
    "D": (30, 17, 17, 17, 17, 17, 30),
    "E": (31, 16, 16, 30, 16, 16, 31),
    "F": (31, 16, 16, 30, 16, 16, 16),
    "G": (14, 17, 16, 23, 17, 17, 15),
    "H": (17, 17, 17, 31, 17, 17, 17),
    "I": (14, 4, 4, 4, 4, 4, 14),
    "J": (7, 2, 2, 2, 18, 18, 12),
    "K": (17, 18, 20, 24, 20, 18, 17),
    "L": (16, 16, 16, 16, 16, 16, 31),
    "M": (17, 27, 21, 21, 17, 17, 17),
    "N": (17, 25, 21, 19, 17, 17, 17),
    "O": (14, 17, 17, 17, 17, 17, 14),
    "P": (30, 17, 17, 30, 16, 16, 16),
    "Q": (14, 17, 17, 17, 21, 18, 13),
    "R": (30, 17, 17, 30, 20, 18, 17),
    "S": (15, 16, 16, 14, 1, 1, 30),
    "T": (31, 4, 4, 4, 4, 4, 4),
    "U": (17, 17, 17, 17, 17, 17, 14),
    "V": (17, 17, 17, 17, 17, 10, 4),
    "W": (17, 17, 17, 21, 21, 27, 17),
    "X": (17, 17, 10, 4, 10, 17, 17),
    "Y": (17, 17, 10, 4, 4, 4, 4),
    "Z": (31, 1, 2, 4, 8, 16, 31),
}


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


class _PngCanvas:
    """Zero-dependency RGB pixel canvas that encodes valid PNG files via stdlib zlib."""

    def __init__(self, width: int = 800, height: int = 440, bg: _RGB = _WHITE) -> None:
        self.width = width
        self.height = height
        self._buf = bytearray(bg * (width * height))

    def set_pixel(self, x: int, y: int, color: _RGB) -> None:
        if 0 <= x < self.width and 0 <= y < self.height:
            idx = (y * self.width + x) * 3
            self._buf[idx] = color[0]
            self._buf[idx + 1] = color[1]
            self._buf[idx + 2] = color[2]

    def fill_rect(self, x0: int, y0: int, x1: int, y1: int, color: _RGB) -> None:
        cx0 = max(0, min(x0, x1))
        cx1 = min(self.width - 1, max(x0, x1))
        cy0 = max(0, min(y0, y1))
        cy1 = min(self.height - 1, max(y0, y1))
        if cx0 > cx1 or cy0 > cy1:
            return
        row_bytes = bytes(color) * (cx1 - cx0 + 1)
        for y in range(cy0, cy1 + 1):
            start = (y * self.width + cx0) * 3
            self._buf[start : start + len(row_bytes)] = row_bytes

    def draw_line(
        self, x0: int, y0: int, x1: int, y1: int, color: _RGB, thickness: int = 1
    ) -> None:
        dx = abs(x1 - x0)
        dy = abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx - dy
        r = max(0, thickness // 2)
        while True:
            if r == 0:
                self.set_pixel(x0, y0, color)
            else:
                self.fill_rect(x0 - r, y0 - r, x0 + r, y0 + r, color)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 > -dy:
                err -= dy
                x0 += sx
            if e2 < dx:
                err += dx
                y0 += sy

    def draw_circle(self, cx: int, cy: int, radius: int, color: _RGB) -> None:
        r2 = radius * radius
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                if dx * dx + dy * dy <= r2:
                    self.set_pixel(cx + dx, cy + dy, color)

    def draw_text(
        self, x: int, y: int, text: str, color: _RGB = _SLATE_900, scale: int = 2
    ) -> None:
        cursor = x
        for ch in text.upper():
            glyph = _FONT_5X7.get(ch, _FONT_5X7[" "])
            for row_idx, bits in enumerate(glyph):
                for col_idx in range(5):
                    if bits & (1 << (4 - col_idx)):
                        px = cursor + col_idx * scale
                        py = y + row_idx * scale
                        self.fill_rect(px, py, px + scale - 1, py + scale - 1, color)
            cursor += 6 * scale

    def to_png_bytes(self) -> bytes:
        stride = self.width * 3
        raw_rows = bytearray()
        for y in range(self.height):
            raw_rows.append(0)  # PNG filter type 0 (None)
            row_start = y * stride
            raw_rows.extend(self._buf[row_start : row_start + stride])
        ihdr = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        idat = zlib.compress(bytes(raw_rows), level=6)
        return (
            b"\x89PNG\r\n\x1a\n"
            + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", idat)
            + _png_chunk(b"IEND", b"")
        )

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.to_png_bytes())
        return path


def _load_matplotlib_pyplot():
    try:
        mpl = importlib.import_module("matplotlib")
        mpl.use("Agg")
        return importlib.import_module("matplotlib.pyplot")
    except ImportError:
        return None


def _draw_axes_grid(
    canvas: _PngCanvas,
    *,
    title: str,
    y_max: float,
    left: int = 85,
    right: int = 760,
    top: int = 65,
    bottom: int = 365,
    y_suffix: str = "",
) -> None:
    canvas.draw_text(left, 20, title, _SLATE_900, scale=2)
    for step in range(5):
        frac = step / 4.0
        y = int(bottom - frac * (bottom - top))
        canvas.draw_line(left, y, right, y, _GRID, thickness=1)
        val = frac * y_max
        lbl = f"{val:.0f}{y_suffix}" if y_max >= 5 else f"{val:.2f}{y_suffix}"
        canvas.draw_text(12, y - 5, lbl[:7], _SLATE_600, scale=1)
    canvas.draw_line(left, top, left, bottom, _AXIS, thickness=2)
    canvas.draw_line(left, bottom, right, bottom, _AXIS, thickness=2)


def _render_bar_chart_fallback(
    out_path: Path,
    *,
    title: str,
    labels: Sequence[str],
    values: Sequence[float],
    colors: Sequence[_RGB],
    y_suffix: str = "",
    y_max_override: float | None = None,
) -> Path:
    canvas = _PngCanvas()
    left, right, top, bottom = 85, 760, 65, 365
    y_max = y_max_override or max(1.0, max(values, default=1.0) * 1.15)
    _draw_axes_grid(
        canvas,
        title=title,
        y_max=y_max,
        left=left,
        right=right,
        top=top,
        bottom=bottom,
        y_suffix=y_suffix,
    )

    if not labels:
        canvas.draw_text(260, 200, "NO DATA AVAILABLE", _SLATE_600, scale=2)
        return canvas.write(out_path)

    plot_w = right - left
    slot_w = plot_w / len(labels)
    bar_w = max(8, min(64, int(slot_w * 0.62)))
    for idx, (label, val) in enumerate(zip(labels, values, strict=True)):
        cx = int(left + (idx + 0.5) * slot_w)
        x0 = cx - bar_w // 2
        x1 = cx + bar_w // 2
        bar_h = int((max(0.0, val) / y_max) * (bottom - top))
        color = colors[idx % len(colors)]
        if bar_h > 0:
            canvas.fill_rect(x0, bottom - bar_h, x1, bottom - 1, color)
        val_txt = (
            f"{val:.0f}{y_suffix}"
            if val >= 5 or float(val).is_integer()
            else f"{val:.2f}{y_suffix}"
        )
        canvas.draw_text(
            max(left, cx - len(val_txt) * 3),
            max(top, bottom - bar_h - 14),
            val_txt,
            _SLATE_900,
            scale=1,
        )
        short_lbl = label[:10]
        canvas.draw_text(
            max(8, cx - len(short_lbl) * 3), bottom + 14, short_lbl, _SLATE_600, scale=1
        )

    return canvas.write(out_path)


def render_verdict_mix_chart(summary: SummaryMetrics, out_path: Path) -> Path:
    """Write verdict_mix.png using matplotlib if installed, else pure-Python PNG."""
    labels = ["pass", "pass_with_findings", "needs_review", "fail"]
    values = [float(summary.verdict_counts.get(lbl, 0)) for lbl in labels]

    plt = _load_matplotlib_pyplot()
    if plt is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig, ax = plt.subplots(figsize=(8, 4.4), dpi=100)
        hex_colors = [
            f"#{_VERDICT_COLORS[k][0]:02x}{_VERDICT_COLORS[k][1]:02x}{_VERDICT_COLORS[k][2]:02x}"
            for k in labels
        ]
        bars = ax.bar(labels, values, color=hex_colors)
        ax.set_title("Verdict Mix")
        ax.set_ylabel("Calls")
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        for bar, val in zip(bars, values, strict=True):
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                bar.get_height(),
                f"{int(val)}",
                ha="center",
                va="bottom",
                fontsize=9,
            )
        fig.tight_layout()
        fig.savefig(out_path)
        plt.close(fig)
        return out_path

    short_labels = ["PASS", "FINDINGS", "REVIEW", "FAIL"]
    colors = [_VERDICT_COLORS[k] for k in labels]
    return _render_bar_chart_fallback(
        out_path,
        title="VERDICT MIX (CALLS)",
        labels=short_labels,
        values=values,
        colors=colors,
    )


def render_b1_rate_chart(aggregates: Sequence[DailyAggregate], out_path: Path) -> Path:
    """Write b1_rate_by_bot_version.png showing daily B1 violation rate (%) per bot_version."""
    grouped = rollup_aggregates(aggregates, "bot_version")
    dates = sorted({d for (d, _, pid) in grouped if pid == "B1"})
    bot_versions = sorted({bv for (_, bv, pid) in grouped if pid == "B1"})

    series: dict[str, list[float | None]] = {}
    max_pct = 10.0
    for bv in bot_versions:
        pts: list[float | None] = []
        for d in dates:
            n_calls, n_viol = grouped.get((d, bv, "B1"), (0, 0))
            if n_calls > 0:
                pct = 100.0 * n_viol / n_calls
                max_pct = max(max_pct, pct)
                pts.append(pct)
            else:
                pts.append(None)
        series[bv] = pts

    plt = _load_matplotlib_pyplot()
    if plt is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig, ax = plt.subplots(figsize=(8, 4.4), dpi=100)
        for bv, pts in series.items():
            xs = [d for d, p in zip(dates, pts, strict=True) if p is not None]
            ys = [p for p in pts if p is not None]
            if xs:
                ax.plot(xs, ys, marker="o", linewidth=2, label=f"bot {bv}")
        ax.set_title("B1 Violation Rate (%) by Bot Version per Day")
        ax.set_ylabel("Violation Rate (%)")
        ax.set_xlabel("Date")
        ax.grid(True, linestyle="--", alpha=0.4)
        if series:
            ax.legend()
        fig.tight_layout()
        fig.savefig(out_path)
        plt.close(fig)
        return out_path

    canvas = _PngCanvas()
    left, right, top, bottom = 85, 760, 65, 365
    y_max = min(100.0, max(15.0, max_pct * 1.2))
    _draw_axes_grid(
        canvas,
        title="B1 RATE BY BOT VERSION PER DAY (%)",
        y_max=y_max,
        left=left,
        right=right,
        top=top,
        bottom=bottom,
        y_suffix="%",
    )

    if not dates or not bot_versions:
        canvas.draw_text(260, 200, "NO B1 DATA AVAILABLE", _SLATE_600, scale=2)
        return canvas.write(out_path)

    n_dates = len(dates)
    x_coords = [
        left + int((i / max(1, n_dates - 1)) * (right - left))
        if n_dates > 1
        else (left + right) // 2
        for i in range(n_dates)
    ]
    for x, d_str in zip(x_coords, dates, strict=True):
        short_d = d_str[5:] if len(d_str) >= 10 else d_str
        canvas.draw_text(max(8, x - len(short_d) * 3), bottom + 14, short_d, _SLATE_600, scale=1)

    for idx, bv in enumerate(bot_versions):
        color = _SERIES_COLORS[idx % len(_SERIES_COLORS)]
        pts = series[bv]
        coords: list[tuple[int, int]] = []
        for x, val in zip(x_coords, pts, strict=True):
            if val is not None:
                y = int(bottom - (min(val, y_max) / y_max) * (bottom - top))
                coords.append((x, y))
        for p0, p1 in zip(coords, coords[1:], strict=False):
            canvas.draw_line(p0[0], p0[1], p1[0], p1[1], color, thickness=3)
        for cx, cy in coords:
            canvas.draw_circle(cx, cy, 5, color)

        leg_x = left + idx * 140
        canvas.fill_rect(leg_x, 402, leg_x + 16, 412, color)
        canvas.draw_text(leg_x + 22, 403, f"BOT {bv}", _SLATE_900, scale=1)

    return canvas.write(out_path)


def render_policy_f1_chart(bench: BenchHeadline, out_path: Path) -> Path:
    """Write policy_f1.png from bench.json per-policy F1 metrics."""
    items = sorted(
        (pid, float(vals["f1"]))
        for pid, vals in bench.per_policy.items()
        if isinstance(vals.get("f1"), int | float)
    )
    labels = [pid for pid, _ in items]
    values = [f1 for _, f1 in items]

    plt = _load_matplotlib_pyplot()
    if plt is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig, ax = plt.subplots(figsize=(8, 4.4), dpi=100)
        bars = ax.bar(labels, values, color="#3B82F6")
        ax.set_title("Per-Policy F1 (Benchmark)")
        ax.set_ylabel("F1 Score")
        ax.set_ylim(0.0, 1.05)
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        for bar, val in zip(bars, values, strict=True):
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                bar.get_height(),
                f"{val:.2f}",
                ha="center",
                va="bottom",
                fontsize=8,
            )
        fig.tight_layout()
        fig.savefig(out_path)
        plt.close(fig)
        return out_path

    colors = [_SERIES_COLORS[0] if v >= 0.8 else _VERDICT_COLORS["needs_review"] for v in values]
    return _render_bar_chart_fallback(
        out_path,
        title="PER-POLICY F1 SCORE",
        labels=labels,
        values=values,
        colors=colors,
        y_max_override=1.0,
    )


def generate_charts(summary: SummaryMetrics, charts_dir: Path | str) -> list[Path]:
    """Generate all applicable PNG charts into charts_dir and return their paths."""
    target_dir = Path(charts_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    generated: list[Path] = [
        render_verdict_mix_chart(summary, target_dir / "verdict_mix.png"),
        render_b1_rate_chart(summary.aggregates, target_dir / "b1_rate_by_bot_version.png"),
    ]
    if summary.bench is not None and summary.bench.per_policy:
        generated.append(render_policy_f1_chart(summary.bench, target_dir / "policy_f1.png"))
    return generated


__all__ = [
    "generate_charts",
    "render_b1_rate_chart",
    "render_policy_f1_chart",
    "render_verdict_mix_chart",
]
