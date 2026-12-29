"""Per-installation theme and branding (``presentation.theme``).

The colour keys map onto the web UI's design tokens of the same name
(``surface_app`` -> ``--co-surface-app``); ``frontend/web/src/utils/theme.js``
holds the same list. ``name``, ``logo`` and ``favicon`` brand the installation.
"""

import logging
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Default value of each themable token, as declared in
# frontend/web/src/styles/tokens.css; the contrast check measures a pair the
# configuration leaves half unset against these.
THEME_COLOR_DEFAULTS: Dict[str, str] = {
    "surface_app": "#0b2422",
    "surface_raised": "#123230",
    "surface_menu": "#123230",
    "surface_floating": "#123230",
    "surface_floating_strong": "#123230",
    "surface_drawer": "#123230",
    "surface_drawer_strong": "#123230",
    "surface_popover": "#123230",
    "surface_popover_strong": "#123230",
    "surface_dropdown": "#123230",
    "surface_dropdown_soft": "#123230",
    "surface_control": "#0e2a28",
    "surface_button": "#1b423e",
    "surface_button_hover": "#24524d",
    "surface_hover": "rgba(191, 230, 214, 0.1)",
    "scrim": "rgba(4, 16, 15, 0.7)",
    "scrim_sheet": "rgba(4, 16, 15, 0.55)",
    "text_strong": "#ecf7f1",
    "text_bright": "#ecf7f1",
    "text": "#ecf7f1",
    "text_soft": "#b3cfc5",
    "text_subtle": "#b3cfc5",
    "text_muted": "#b3cfc5",
    "text_dim": "#86aa9f",
    "text_faint": "#86aa9f",
    "text_disabled": "#5d8f85",
    "text_base": "#ecf7f1",
    "text_on_color": "#0b2422",
    "text_on_bright": "#0b2422",
    "highlight": "#bfe6d6",
    "border": "#35635c",
    "border_subtle": "#24524d",
    "border_strong": "#5d8f85",
    "handle": "#5d8f85",
    "scrollbar": "#35635c",
    "accent": "#ff6d8b",
    "accent_hover": "#ff8fa6",
    "accent_contrast": "#2c0611",
    "danger": "#ff8a8a",
    "danger_hover": "#ffa0a0",
    "danger_soft": "#ff9494",
    "warning": "#f59e0b",
    "success": "#3ddc97",
    "success_hover": "#6be3ae",
    "staged": "#f0b429",
    "staged_surface": "#4a3500",
    "staged_text": "#ffe8b0",
    "light_surface_app": "#fff",
    "light_text": "#213547",
}
THEME_COLOR_KEYS = tuple(THEME_COLOR_DEFAULTS)

# An accent without its own contrast colour gets white text in the web UI
# (theme.js), not the default dark ink.
_ACCENT_CONTRAST_FALLBACK = "#fff"

# Text on the surface it is used on; each pair must reach 4.5:1.
CONTRAST_PAIRS: Tuple[Tuple[str, str], ...] = tuple(
    [
        (text, surface)
        for surface in ("surface_app", "surface_raised", "surface_control")
        for text in (
            "text_strong",
            "text",
            "text_soft",
            "text_muted",
            "text_dim",
            "text_faint",
            "highlight",
        )
    ]
    + [
        ("text", "surface_button"),
        ("text_soft", "surface_button"),
        ("accent_contrast", "accent"),
        ("text_on_color", "danger"),
        ("text_on_color", "warning"),
        ("text_on_color", "success"),
        ("text_on_color", "staged"),
        ("staged_text", "staged_surface"),
        ("light_text", "light_surface_app"),
    ]
)
MIN_CONTRAST = 4.5

# Plain CSS colours only, matched whole: hex, or rgb()/hsl() with numeric
# channels in comma or space syntax. Whitespace is spaces only. Anything else
# could smuggle another declaration into the page.
_N = r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
_ALPHA = rf"{_N}%?"
_S = r" *"
_CSS_COLOR = re.compile(
    r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})"
    rf"|rgba?\({_S}{_N}{_S},{_S}{_N}{_S},{_S}{_N}{_S}(?:,{_S}{_ALPHA}{_S})?\)"
    rf"|rgba?\({_S}{_N}%{_S},{_S}{_N}%{_S},{_S}{_N}%{_S}(?:,{_S}{_ALPHA}{_S})?\)"
    rf"|rgba?\({_S}{_N}%? +{_N}%? +{_N}%?{_S}(?:/{_S}{_ALPHA}{_S})?\)"
    rf"|hsla?\({_S}{_N}(?:deg)?{_S},{_S}{_N}%{_S},{_S}{_N}%{_S}(?:,{_S}{_ALPHA}{_S})?\)"
    rf"|hsla?\({_S}{_N}(?:deg)? +{_N}%? +{_N}%?{_S}(?:/{_S}{_ALPHA}{_S})?\)"
)
_CSS_COLOR_MAX_LEN = 64
_NAME_MAX_LEN = 60
# A file beside schema_config.json, named without any directory part.
_ASSET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.(svg|png|webp|ico)")
ASSET_MEDIA_TYPES = {
    "svg": "image/svg+xml",
    "png": "image/png",
    "webp": "image/webp",
    "ico": "image/x-icon",
}


def _is_colour(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= _CSS_COLOR_MAX_LEN
        and _CSS_COLOR.fullmatch(value) is not None
    )


def _is_name(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value.strip()) <= _NAME_MAX_LEN
        and value.isprintable()
    )


def _is_asset(value: Any) -> bool:
    return (
        isinstance(value, str)
        and _ASSET_NAME.fullmatch(value) is not None
        and ".." not in value
    )


def keep_valid_theme_entries(value: Any) -> Dict[str, str]:
    """The known, valid entries of ``value``; every other one is logged and skipped."""
    if not isinstance(value, dict):
        if value is not None:
            logger.warning("presentation.theme must be an object; ignoring it")
        return {}
    kept = {}
    for key, entry in value.items():
        if key in THEME_COLOR_DEFAULTS:
            valid = _is_colour(entry)
        elif key == "name":
            valid = _is_name(entry)
        elif key in ("logo", "favicon"):
            valid = _is_asset(entry)
        else:
            valid = False
        if valid:
            kept[key] = entry.strip() if key == "name" else entry
        else:
            logger.warning("Skipping invalid presentation.theme entry %r", key)
    return kept


def _number(text: str, scale: float) -> float:
    return float(text[:-1]) * scale / 100 if text.endswith("%") else float(text)


def _hsl_to_rgb(h: float, s: float, lightness: float) -> List[float]:
    h, s, lightness = h % 360 / 360, s / 100, lightness / 100
    q = lightness * (1 + s) if lightness < 0.5 else lightness + s - lightness * s
    p = 2 * lightness - q

    def channel(t: float) -> float:
        t %= 1
        if t < 1 / 6:
            return p + (q - p) * 6 * t
        if t < 1 / 2:
            return q
        if t < 2 / 3:
            return p + (q - p) * (2 / 3 - t) * 6
        return p

    return [channel(h + 1 / 3) * 255, channel(h) * 255, channel(h - 1 / 3) * 255]


def parse_colour(value: str) -> Optional[Tuple[float, float, float, float]]:
    """``value`` as (r, g, b, alpha) with channels 0-255; None when unreadable."""
    value = value.strip()
    if value.startswith("#"):
        digits = value[1:]
        if len(digits) in (3, 4):
            digits = "".join(c * 2 for c in digits)
        parts = [int(digits[i : i + 2], 16) for i in range(0, len(digits), 2)]
        alpha = parts[3] / 255 if len(parts) == 4 else 1.0
        return (parts[0], parts[1], parts[2], alpha)
    match = re.fullmatch(r"(rgba?|hsla?)\((.*)\)", value)
    if not match:
        return None
    args = [a for a in re.split(r"[ ,/]+", match.group(2).strip()) if a]
    if len(args) not in (3, 4):
        return None
    alpha = _number(args[3], 1) if len(args) == 4 else 1.0
    if match.group(1).startswith("rgb"):
        rgb = [_number(a, 255) for a in args[:3]]
    else:
        rgb = _hsl_to_rgb(
            float(args[0].removesuffix("deg")),
            float(args[1].rstrip("%")),
            float(args[2].rstrip("%")),
        )
    clamp = [min(max(c, 0.0), 255.0) for c in rgb]
    return (clamp[0], clamp[1], clamp[2], min(max(alpha, 0.0), 1.0))


def _luminance(rgb: Iterable[float]) -> float:
    def lin(c: float) -> float:
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (lin(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(text: str, background: str) -> Optional[float]:
    """WCAG contrast of ``text`` over ``background``; None for an unreadable or
    translucent background, whose result depends on what lies beneath."""
    fg, bg = parse_colour(text), parse_colour(background)
    if fg is None or bg is None or bg[3] < 1:
        return None
    rgb = [fg[i] * fg[3] + bg[i] * (1 - fg[3]) for i in range(3)]
    hi, lo = sorted((_luminance(rgb), _luminance(bg[:3])), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def low_contrast_pairs(theme: Dict[str, str]) -> List[Tuple[str, str, float]]:
    """The text/surface pairs of ``theme`` (over the defaults) below 4.5:1."""
    colours = dict(THEME_COLOR_DEFAULTS)
    if "accent" in theme:
        colours["accent_contrast"] = _ACCENT_CONTRAST_FALLBACK
    colours.update({k: v for k, v in theme.items() if k in THEME_COLOR_DEFAULTS})
    failing = []
    for text, surface in CONTRAST_PAIRS:
        ratio = contrast_ratio(colours[text], colours[surface])
        if ratio is not None and ratio < MIN_CONTRAST:
            failing.append((text, surface, ratio))
    return failing


def warn_low_contrast(theme: Dict[str, str]) -> None:
    for text, surface, ratio in low_contrast_pairs(theme):
        logger.warning(
            "presentation.theme: %s on %s has contrast %.2f:1, below %.1f:1",
            text,
            surface,
            ratio,
            MIN_CONTRAST,
        )


def resolve_asset(config_path: str, file_name: Optional[str]) -> Optional[str]:
    """The path of a branding file beside the schema config, or None if absent."""
    if not file_name or not _is_asset(file_name):
        return None
    path = os.path.join(os.path.dirname(os.path.abspath(config_path)), file_name)
    return path if os.path.isfile(path) else None
