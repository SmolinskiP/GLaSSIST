"""Export the built-in animation pages as self-contained wallpaper documents."""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

import utils

WALLPAPER_PREFIX = "/wallpaper/v1"
WALLPAPER_EVENTS = f"{WALLPAPER_PREFIX}/events"
WALLPAPER_THEMES = f"{WALLPAPER_PREFIX}/themes/"
FALLBACK_THEME = "constellation"
FRONTEND = Path(__file__).with_name("frontend")
RUNTIME_TAG = '<script src="theme-runtime.js"></script>'
EDGE_FADE_TAG = '<link rel="stylesheet" href="theme-edge-fade.css" />'


@lru_cache(maxsize=None)
def export_theme(theme: str) -> tuple[dict, bytes]:
    """Return a versioned manifest and a sandbox-ready document for a built-in theme."""
    if theme not in utils.ANIMATION_THEMES or theme == "classic":
        raise ValueError(f"Unknown wallpaper theme: {theme}")
    document = (FRONTEND / f"{theme}.html").read_text(encoding="utf-8")
    if RUNTIME_TAG not in document:
        raise ValueError(f"Theme does not use the shared runtime: {theme}")
    runtime = (FRONTEND / "theme-runtime.js").read_text(encoding="utf-8")
    document = document.replace(
        RUNTIME_TAG, f"<script>window.GLaSSISTWallpaper = true;\n{runtime}</script>", 1,
    )
    if EDGE_FADE_TAG in document:
        fade = (FRONTEND / "theme-edge-fade.css").read_text(encoding="utf-8")
        document = document.replace(EDGE_FADE_TAG, f"<style>{fade}</style>", 1)
    policy = (
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        'script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data: blob:">'
    )
    document = document.replace("<head>", "<head>" + policy, 1)
    document = document.replace(
        "</head>", "<style>html, body { background: transparent !important; }</style></head>", 1,
    )
    payload = document.encode("utf-8")
    return {"id": theme, "version": hashlib.sha256(payload).hexdigest()[:16]}, payload


def resolve_wallpaper_theme(theme: str) -> dict:
    """Resolve the selected animation, using Constellation for Classic Ring."""
    if theme == "classic":
        theme = FALLBACK_THEME
    return export_theme(theme)[0]
