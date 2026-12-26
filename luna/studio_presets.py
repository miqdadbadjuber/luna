# Copyright (C) 2026 Miqdad
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# This file is part of Luna. See LICENSE and NOTICE at the repository root.

"""Saved Studio presets: reusable look and export settings shared by every project.

All presets live in one ``studio_presets.json`` under the storage root. A preset never
holds subtitle text, music, cuts, or anything else that belongs to a single video.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from . import storage_manager, studio_service, vault_service

PRESET_MODES = ("ai_clip", "full_video")
MAX_PRESETS_PER_MODE = 50
MAX_NAME_LENGTH = 40
SUBTITLE_SIZES = {"small", "medium", "large", "custom"}
SUBTITLE_POSITIONS = {"bottom", "middle", "top", "custom"}

_LOCK = threading.RLock()


class PresetError(ValueError):
    """The request cannot be saved as a preset."""


class PresetNameTaken(PresetError):
    """Another preset of the same mode already uses this name."""


class PresetFileError(RuntimeError):
    """The presets file exists but cannot be read, so it must not be overwritten."""


def _presets_path() -> str:
    return os.path.join(storage_manager.get_storage_root(), storage_manager.STUDIO_PRESETS_FILE)


def _clean_mode(mode: Any) -> str:
    if mode not in PRESET_MODES:
        raise PresetError("Unknown Studio mode")
    return str(mode)


def _clean_name(name: Any) -> str:
    cleaned = " ".join(name.split()) if isinstance(name, str) else ""
    if not cleaned:
        raise PresetError("Enter a preset name")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise PresetError(f"Preset names can have up to {MAX_NAME_LENGTH} characters")
    return cleaned


def _clean_settings(mode: str, raw: Any) -> Dict[str, Any]:
    """Keep only the look and export fields of this mode, within the ranges Studio allows."""
    if not isinstance(raw, dict):
        raise PresetError("Preset settings are missing")
    try:
        if mode == "full_video":
            return {
                "color": studio_service._sanitize_color(raw.get("color")),
                "cropRatio": studio_service._sanitize_crop_ratio(raw.get("cropRatio")),
                "audioEnhance": studio_service._sanitize_audio_enhance(raw.get("audioEnhance")),
            }
        style = str(raw.get("subStyle") or "none")
        size = str(raw.get("subSize") or "medium")
        pos = str(raw.get("subPos") or "bottom")
        return {
            "subStyle": style if style in studio_service.STUDIO_SUB_PRESETS else "none",
            "subSize": size if size in SUBTITLE_SIZES else "medium",
            "customScale": max(45, min(200, studio_service._safe_int(raw.get("customScale"), 100))),
            "subPos": pos if pos in SUBTITLE_POSITIONS else "bottom",
            "posX": max(15.0, min(85.0, studio_service._safe_float(raw.get("posX"), 50.0))),
            "posY": max(10.0, min(92.0, studio_service._safe_float(raw.get("posY"), 78.0))),
        }
    except (TypeError, ValueError, OverflowError) as exc:
        raise PresetError("Preset settings are not valid") from exc


def _read_all() -> List[Dict[str, Any]]:
    path = _presets_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise PresetFileError(f"Could not read {storage_manager.STUDIO_PRESETS_FILE}") from exc
    raw_presets = data.get("presets") if isinstance(data, dict) else None
    if not isinstance(raw_presets, list):
        raise PresetFileError(f"{storage_manager.STUDIO_PRESETS_FILE} has an unexpected format")

    presets: List[Dict[str, Any]] = []
    for item in raw_presets:
        # The file can be edited by hand: skip a broken entry instead of losing the whole list.
        if not isinstance(item, dict) or not item.get("id"):
            continue
        try:
            mode = _clean_mode(item.get("mode"))
            presets.append({
                "id": str(item["id"]),
                "name": _clean_name(item.get("name")),
                "mode": mode,
                "settings": _clean_settings(mode, item.get("settings")),
                "updated_at": studio_service._safe_float(item.get("updated_at"), 0.0),
            })
        except PresetError:
            continue
    return presets


def _write_all(presets: List[Dict[str, Any]]) -> None:
    vault_service._atomic_write_json(_presets_path(), {"version": 1, "presets": presets})


def list_presets(mode: Any) -> List[Dict[str, Any]]:
    """Return the presets of one Studio mode, sorted by name."""
    wanted = _clean_mode(mode)
    with _LOCK:
        presets = _read_all()
    return sorted((p for p in presets if p["mode"] == wanted), key=lambda p: p["name"].casefold())


def save_preset(mode: Any, name: Any, settings: Any, replace: bool = False) -> Dict[str, Any]:
    """Save a preset. A taken name raises PresetNameTaken unless ``replace`` is true."""
    clean_mode = _clean_mode(mode)
    clean_name = _clean_name(name)
    clean_settings = _clean_settings(clean_mode, settings)
    with _LOCK:
        presets = _read_all()
        same_mode = [p for p in presets if p["mode"] == clean_mode]
        existing: Optional[Dict[str, Any]] = next(
            (p for p in same_mode if p["name"].casefold() == clean_name.casefold()), None
        )
        if existing and not replace:
            raise PresetNameTaken(f'A preset named "{existing["name"]}" already exists')
        if existing is None:
            if len(same_mode) >= MAX_PRESETS_PER_MODE:
                raise PresetError(f"You can save up to {MAX_PRESETS_PER_MODE} presets. Delete one first")
            existing = {"id": f"preset_{uuid.uuid4().hex[:12]}", "mode": clean_mode}
            presets.append(existing)
        existing.update(name=clean_name, settings=clean_settings, updated_at=round(time.time(), 3))
        _write_all(presets)
        return dict(existing)


def delete_preset(preset_id: str) -> bool:
    with _LOCK:
        presets = _read_all()
        kept = [p for p in presets if p["id"] != preset_id]
        if len(kept) == len(presets):
            return False
        _write_all(kept)
        return True
