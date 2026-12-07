#!/usr/bin/env python3
"""Fetch Claude and Antigravity usage and output waybar-compatible JSON."""

import contextlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from gtk_widgets.lib.files import replace_text
from gtk_widgets.lib.parse import ParseError
from gtk_widgets.lib.paths import module_child
from gtk_widgets.lib.theme import colors as theme_colors
from gtk_widgets.widgets.agent_usage import api
from gtk_widgets.widgets.agent_usage.parse import (
    AgyGroup,
    AgyUsage,
    ChargeCache,
    Usage,
    Window,
    parse_agy_usage,
    parse_charge_cache,
    parse_usage,
)
from gtk_widgets.widgets.agent_usage.usage import (
    UsageError,
    describe_charge_date,
    format_reset_absolute,
    format_reset_compact,
    format_reset_relative,
    reset_in_future,
    roll_charge_date,
    severity,
)

SUBSCRIPTION_CACHE = Path.home() / ".claude" / "subscription_cache.json"
USAGE_CACHE = Path.home() / ".claude" / "usage_cache.json"
AGY_CACHE = (
    Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    / "gtk-widgets"
    / "agy_usage_cache.json"
)
CACHE_TTL = 600  # 10 minutes

CLAUDE_ICON = "\u2733"  # ✳ (matches tmux-plugins)
GEMINI_ICON = "\u2726"  # ✦ (matches tmux-plugins)
GEMINI_GROUP_NAME = "Gemini Models"

_SEVERITY_TOKEN = {"low": "GREEN", "medium": "YELLOW", "high": "RED"}
_FALLBACK_COLORS = {
    "PEACH": "fab387",
    "BLUE": "89b4fa",
    "GREEN": "a6e3a1",
    "YELLOW": "f9e2af",
    "RED": "f38ba8",
    "OVERLAY1": "7f849c",
    "SURFACE2": "585b70",
}


def _load_palette() -> dict[str, str]:
    try:
        return theme_colors()
    except OSError, ValueError, ParseError:
        return _FALLBACK_COLORS


def _color(palette: dict[str, str], token: str) -> str:
    return f"#{palette.get(token, _FALLBACK_COLORS[token])}"


def load_usage_cache() -> tuple[Usage | None, bool]:
    """Load cached Claude usage data and freshness flag."""
    try:
        data: object = json.loads(USAGE_CACHE.read_text())
    except FileNotFoundError, ValueError:
        return None, False
    match parse_usage(data):
        case ParseError():
            return None, False
        case cache:
            return cache, time.time() - cache.cached_at < CACHE_TTL


def fetch_usage(token: str) -> Usage | UsageError:
    """Fetch Claude usage data from the API and save it to the cache."""
    match api.get("/api/oauth/usage", api.oauth_headers(token), parse_usage):
        case UsageError() as e:
            return e
        case usage:
            pass
    try:
        _ = replace_text(
            USAGE_CACHE, json.dumps({**usage.raw, "_cached_at": time.time()})
        )
    except OSError as e:
        return UsageError(str(e))
    return usage


def fetch_claude() -> Usage | UsageError:
    """Load OAuth token and fetch Claude usage."""
    match api.load_token():
        case UsageError() as e:
            return e
        case token:
            return fetch_usage(token)


def load_agy_cache() -> tuple[AgyUsage | None, bool]:
    """Load cached Antigravity usage data and freshness flag."""
    try:
        data: object = json.loads(AGY_CACHE.read_text())
    except FileNotFoundError, ValueError:
        return None, False
    match parse_agy_usage(data):
        case ParseError():
            return None, False
        case cache:
            return cache, time.time() - cache.cached_at < CACHE_TTL


def fetch_agy() -> AgyUsage | UsageError:
    """Fetch Antigravity usage via `agy usage --json` and save it to the cache."""
    match api.fetch_agy_usage():
        case UsageError() as e:
            return e
        case agy:
            pass
    try:
        _ = replace_text(AGY_CACHE, json.dumps({**agy.raw, "_cached_at": time.time()}))
    except OSError as e:
        return UsageError(str(e))
    return agy


def load_charge_cache() -> ChargeCache:
    """subscription_cache.json; a missing, unreadable or malformed one is empty."""
    try:
        data: object = json.loads(SUBSCRIPTION_CACHE.read_text())
    except FileNotFoundError, ValueError:
        return ChargeCache()
    match parse_charge_cache(data):
        case ParseError():
            return ChargeCache()
        case cache:
            return cache


def load_cached_charge_date() -> str | None:
    """The next charge: the cached one, rolled forward a month at a time once it passes."""
    charge_date = load_charge_cache().next_charge_date
    return roll_charge_date(charge_date) if charge_date else None


def _gemini_group(agy: AgyUsage | None) -> AgyGroup | None:
    if agy is None or not agy.groups:
        return None
    for group in agy.groups:
        if group.name == GEMINI_GROUP_NAME:
            return group
    return agy.groups[0]


def _bar_windows(windows: list[Window]) -> list[Window]:
    """Select the 5h session and 7d weekly windows for the compact bar."""
    session = next((w for w in windows if w.kind == "session"), None)
    weekly = next((w for w in windows if w.kind == "weekly_all"), None)
    return [w for w in (session, weekly) if w is not None]


def _format_bar_segment(
    icon: str,
    icon_token: str,
    windows: list[Window],
    palette: dict[str, str],
) -> tuple[str, list[float]]:
    """Format '<icon> XX% (h:m) · YY%' with Pango markup and return (segment, percentages)."""
    selected = _bar_windows(windows)
    if not selected:
        return "", []
    muted = _color(palette, "OVERLAY1")
    dot = f' <span color="{muted}">·</span> '
    parts: list[str] = []
    percents: list[float] = []
    for w in selected:
        percents.append(w.percent)
        pct_color = _color(palette, _SEVERITY_TOKEN[severity(w.percent)])
        part = f'<span color="{pct_color}">{round(w.percent)}%</span>'
        if w.kind == "session" and w.resets_at and reset_in_future(w.resets_at):
            part += f' <span size="85%" color="{muted}">({format_reset_compact(w.resets_at)})</span>'
        parts.append(part)
    icon_markup = (
        f'<span font_family="Noto Sans Symbols 2" '
        f'color="{_color(palette, icon_token)}">{icon}</span>'
    )
    return f"{icon_markup} {dot.join(parts)}", percents


def _format_tooltip_windows(windows: list[Window], width: int) -> list[str]:
    lines: list[str] = []
    for w in windows:
        pct = round(w.percent)
        line = f"{w.label + ':':<{width}}{pct:>3}%"
        if w.resets_at and reset_in_future(w.resets_at):
            line += f"  resets {format_reset_absolute(w.resets_at)} ({format_reset_relative(w.resets_at)})"
        lines.append(line)
    return lines


def _build_tooltip(
    claude: Usage | None,
    agy: AgyUsage | None,
    charge_date: str | None,
) -> str:
    all_windows: list[Window] = []
    if claude is not None:
        all_windows.extend(claude.windows)
    if agy is not None:
        for group in agy.groups:
            all_windows.extend(group.windows)
    width = max((len(w.label) for w in all_windows), default=12) + 2

    lines: list[str] = []
    if claude is not None and claude.windows:
        lines.append("Claude")
        lines.extend(_format_tooltip_windows(claude.windows, width))
        if charge_date:
            lines.append(
                f"{'next charge:':<{width}}{describe_charge_date(charge_date)}"
            )

    if agy is not None:
        for group in agy.groups:
            if not group.windows:
                continue
            if lines:
                lines.append("")
            lines.append(group.name)
            lines.extend(_format_tooltip_windows(group.windows, width))
    return "\n".join(lines)


def format_output(
    claude: Usage | None,
    agy: AgyUsage | None,
    *,
    charge_date: str | None = None,
) -> dict[str, str]:
    """Format Claude and Antigravity usage data as compact waybar JSON."""
    palette = _load_palette()
    segments: list[str] = []
    bar_percents: list[float] = []

    if claude is not None and claude.windows:
        seg, pcts = _format_bar_segment(CLAUDE_ICON, "PEACH", claude.windows, palette)
        if seg:
            segments.append(seg)
            bar_percents.extend(pcts)

    gemini = _gemini_group(agy)
    if gemini is not None and gemini.windows:
        seg, pcts = _format_bar_segment(GEMINI_ICON, "BLUE", gemini.windows, palette)
        if seg:
            segments.append(seg)
            bar_percents.extend(pcts)

    if not segments:
        return {"text": "no data", "tooltip": "", "class": "error"}

    divider = f'  <span color="{_color(palette, "SURFACE2")}">│</span>  '
    return {
        "text": divider.join(segments),
        "tooltip": _build_tooltip(claude, agy, charge_date),
        "class": severity(max(bar_percents, default=0)),
    }


def build_report(
    claude: Usage | UsageError,
    agy: AgyUsage | UsageError,
    *,
    charge_date: str | None = None,
) -> dict[str, object]:
    """Combined Claude + Antigravity report dict for --json."""
    out: dict[str, object] = {}
    if isinstance(claude, Usage):
        out.update({k: v for k, v in claude.raw.items() if not k.startswith("_")})
        out["windows"] = [asdict(w) for w in claude.windows]
    else:
        out["windows"] = []
        out["claude_error"] = str(claude)

    if charge_date:
        out["next_charge_date"] = charge_date

    if isinstance(agy, AgyUsage):
        out["agy_groups"] = [
            {"name": g.name, "windows": [asdict(w) for w in g.windows]}
            for g in agy.groups
        ]
    else:
        out["agy_groups"] = []
        out["agy_error"] = str(agy)
    return out


def print_json(
    claude: Usage | UsageError,
    agy: AgyUsage | UsageError,
    *,
    charge_date: str | None = None,
) -> None:
    """Print combined Claude + Antigravity JSON report for the popup."""
    print(json.dumps(build_report(claude, agy, charge_date=charge_date)))


def refresh_cache() -> None:
    """Background-only: fetch fresh data for both providers and update caches."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_claude = pool.submit(fetch_claude)
        f_agy = pool.submit(fetch_agy)
        _ = f_claude.result()
        _ = f_agy.result()


def _resolve_live(
    claude_cached: Usage | None,
    agy_cached: AgyUsage | None,
    *,
    claude_fresh: bool,
    agy_fresh: bool,
    force: bool,
) -> tuple[Usage | UsageError, AgyUsage | UsageError]:
    need_claude = force or claude_cached is None or not claude_fresh
    need_agy = force or agy_cached is None or not agy_fresh

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_claude = pool.submit(fetch_claude) if need_claude else None
        f_agy = pool.submit(fetch_agy) if need_agy else None

        claude_res: Usage | UsageError = (
            f_claude.result()
            if f_claude is not None
            else (claude_cached or UsageError("no cached Claude data"))
        )
        agy_res: AgyUsage | UsageError = (
            f_agy.result()
            if f_agy is not None
            else (agy_cached or UsageError("no cached Antigravity data"))
        )
    return claude_res, agy_res


def main() -> None:
    if "--refresh-cache" in sys.argv:
        refresh_cache()
        return

    force = "--refresh" in sys.argv
    is_json = "--json" in sys.argv
    claude_cached, claude_fresh = load_usage_cache()
    agy_cached, agy_fresh = load_agy_cache()
    charge_date = load_cached_charge_date()

    if (
        claude_cached is not None
        and claude_fresh
        and agy_cached is not None
        and agy_fresh
        and not force
    ):
        if is_json:
            print_json(claude_cached, agy_cached, charge_date=charge_date)
        else:
            print(
                json.dumps(
                    format_output(claude_cached, agy_cached, charge_date=charge_date)
                )
            )
        return

    if not is_json:
        if claude_cached is not None or agy_cached is not None:
            print(
                json.dumps(
                    format_output(claude_cached, agy_cached, charge_date=charge_date)
                )
            )
        else:
            print(json.dumps({"text": "fetching…", "tooltip": "", "class": "error"}))
        # Refresh cache in background so waybar gets output immediately
        if __spec__ is not None:
            cmd, env = module_child(__spec__.name)  # __name__ is __main__ under -m
            with contextlib.suppress(OSError):
                _ = subprocess.Popen(
                    [*cmd, "--refresh-cache"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        return

    # --json with stale/missing cache or --refresh: fetch synchronously in parallel
    claude_res, agy_res = _resolve_live(
        claude_cached,
        agy_cached,
        claude_fresh=claude_fresh,
        agy_fresh=agy_fresh,
        force=force,
    )
    print_json(claude_res, agy_res, charge_date=charge_date)


if __name__ == "__main__":
    main()
