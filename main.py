from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request
import zipfile
import winreg
from pathlib import Path

import pystray
import websocket
from PIL import Image, ImageDraw
from pypresence import Presence
from pypresence.types import ActivityType

APP_TITLE = "osu!Lazer Presence"
CONFIG_FOLDER = "LazerPresence"
CONFIG_FILE = "config.json"
DEFAULT_DISCORD_CLIENT_ID = "1580310947141255168"

DISCORD_IMAGE_ASSET = "osu-icon"  # upload this exact key in Discord's Art Assets
DISCORD_IMAGE_TOOLTIP = "osu!lazer"
TOSU_WS_URL = "ws://127.0.0.1:24050/websocket/v2"
TOSU_HTTP_URL = "http://127.0.0.1:24050/json/v2"
TOSU_RELEASE_API = "https://api.github.com/repos/tosuapp/tosu/releases/latest"
BEATMAP_API = "https://catboy.best/api/v2/search"
OSU_TITLE_PREFIX = "osu! - "

CHECK_EVERY = 0.20
DISCORD_RETRY_GAP = 5.0
DISCORD_UPDATE_GAP = 4.0  # Discord is not going to redraw this 240 times a second :')
TOSU_RETRY_GAP = 2.0
TOSU_HTTP_POLL_GAP = 0.75
TOSU_DATA_MAX_AGE = 4.0
API_TIMEOUT = 5


def resource_path(relative: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    return base / relative


def user_data_path() -> Path:
    base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    folder = base / CONFIG_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def clip(value: object, limit: int = 120) -> str:
    value = " ".join(str(value or "").split())
    if len(value) > limit:
        return value[:limit - 1].rstrip() + "…"
    return value


def as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def as_list(value: object) -> list:
    return value if isinstance(value, list) else []


def safe_float(value: object, default: float | None = None) -> float | None:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def number_at(data: dict, *path: str) -> float | None:
    value: object = data
    for part in path:
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return safe_float(value)


def named_value(value: object) -> str:
    if isinstance(value, dict):
        return str(value.get("name") or value.get("acronym") or value.get("current") or "").strip()
    return str(value or "").strip()


def format_accuracy(value: object) -> str:
    accuracy = safe_float(value)
    if accuracy is None:
        return ""
    if 0 < accuracy <= 1:
        accuracy *= 100
    return f"{accuracy:.2f}%"


def format_pp(value: object) -> str:
    pp = safe_float(value)
    if pp is None:
        return ""
    # 0pp is still a real value - show it like the reference presence does.
    return f"{max(0.0, pp):.0f}pp"


def normalise_rank(value: object) -> str:
    rank = named_value(value).upper().replace(" ", "")
    # Old stable used X / XH for SS / SSH. Lazer and tosu may still return either.
    return {"X": "SS", "XH": "SSH"}.get(rank, rank)


def get_mod_name(value: object) -> str:
    if isinstance(value, list):
        names = [get_mod_name(item).lstrip("+") for item in value]
        names = [name for name in names if name]
        return "+" + "".join(dict.fromkeys(names)) if names else ""

    if isinstance(value, dict):
        name = str(value.get("name") or value.get("acronym") or "").strip()
        if not name:
            return ""
    else:
        name = str(value or "").strip()

    low = name.casefold().replace(" ", "")
    if low in ("", "none", "nomod", "nomods", "+", "+nm"):
        return ""

    # Usually tosu gives a ready-to-display string, e.g. +HDHR.
    name = name.replace(" ", "")
    if name.startswith("+"):
        return name
    if "," in name:
        name = name.replace(",", "")
    return "+" + name


def get_tourney_mods(data: dict) -> str:
    # osu!tourney can expose a separate mod list for each player.
    clients = as_list(as_dict(data.get("tourney")).get("clients"))
    found = []
    for index, client in enumerate(clients):
        client = as_dict(client)
        client_play = as_dict(client.get("play"))
        mods = get_mod_name(client_play.get("mods"))
        if not mods:
            continue
        user = named_value(as_dict(client.get("user")).get("name"))
        team = str(client.get("team") or "").strip().title()
        who = clip(user or team or f"Player {index + 1}", 12)
        found.append(f"{who} {mods}")

    return clip(" | ".join(dict.fromkeys(found)), 64) if found else ""


def get_beatmap(data: dict) -> dict:
    return as_dict(data.get("beatmap"))


def beatmap_title(beatmap: dict) -> str:
    artist = str(beatmap.get("artistUnicode") or beatmap.get("artist") or "").strip()
    title = str(beatmap.get("titleUnicode") or beatmap.get("title") or "").strip()
    version = str(beatmap.get("version") or "").strip()

    if artist and title:
        main = f"{artist} - {title}"
    else:
        main = title or artist

    if version and main:
        return clip(f"{main} [{version}]", 128)
    return clip(main or "Unknown beatmap", 128)


def beatmap_tooltip(beatmap: dict, stars: float | None) -> str:
    stats = as_dict(beatmap.get("stats"))
    bits = []
    if stars is not None and stars > 0:
        bits.append(f"★ {stars:.2f}")

    bpm = number_at(stats, "bpm", "common")
    ar = number_at(stats, "ar", "converted") or number_at(stats, "ar", "original")
    cs = number_at(stats, "cs", "converted") or number_at(stats, "cs", "original")
    od = number_at(stats, "od", "converted") or number_at(stats, "od", "original")

    if bpm and bpm > 0:
        bits.append(f"{bpm:.0f} BPM")
    if ar is not None:
        bits.append(f"AR {ar:.1f}")
    if cs is not None:
        bits.append(f"CS {cs:.1f}")
    if od is not None:
        bits.append(f"OD {od:.1f}")
    if beatmap.get("mapper"):
        bits.append(f"Mapped by {beatmap['mapper']}")

    return clip(" • ".join(bits) or DISCORD_IMAGE_TOOLTIP, 128)


def get_live_values(data: dict, use_results: bool = False) -> dict:
    play = as_dict(data.get("play"))
    results = as_dict(data.get("resultsScreen"))
    source = results if use_results else play

    combo = safe_float(source.get("maxCombo")) if use_results else number_at(source, "combo", "current")
    accuracy = safe_float(source.get("accuracy"))
    pp = number_at(source, "pp", "current")
    rank = normalise_rank(source.get("rank"))
    # In tourney, list each player's actual mods. Otherwise just show the local play mods.
    mods = get_tourney_mods(data) or get_mod_name(source.get("mods"))

    beatmap = get_beatmap(data)
    # Use the full-map rating, not the live/partial rating that can move
    # as the current play progresses. We want one stable SR for the whole map.
    stars = number_at(beatmap, "stats", "stars", "total")

    if accuracy is not None and 0 < accuracy <= 1:
        accuracy *= 100

    return {
        "combo": int(combo) if combo is not None else None,
        "accuracy": accuracy,
        "pp": pp,
        "rank": rank,
        "mods": mods,
        "stars": stars,
        "player": str(source.get("playerName") or play.get("playerName") or "").strip(),
    }


def state_name(data: dict) -> str:
    return named_value(data.get("state")).casefold().replace("_", " ").replace("-", " ").strip()


def classify_state(raw_state: str) -> str:
    state = raw_state.casefold().replace("_", " ").replace("-", " ")
    compact = "".join(ch for ch in state if ch.isalnum())

    if any(word in compact for word in ("gameshutdown", "shutdown", "closed")):
        return "closed"
    if "direct" in compact or "download" in compact:
        return "direct"
    if "editor" in compact or "editing" in compact:
        return "editor"
    if "replay" in compact and ("result" in compact or "ranking" in compact or "aftergamereport" in compact):
        return "replay-results"
    if "result" in compact or "ranking" in compact or "aftergamereport" in compact:
        return "results"
    if "replay" in compact or "watching" in compact or "spectating" in compact:
        return "replay"
    if "multi" in compact and ("songselect" in compact or "selectsong" in compact):
        return "multiplayer-selection"
    if "multi" in compact and ("playing" in compact or compact.endswith("play")):
        return "multiplayer-playing"
    if "playing" in compact or compact in ("play", "paused", "pause"):
        return "playing"
    if "multi" in compact or "lobby" in compact or "room" in compact:
        return "multiplayer"
    if "songselect" in compact or "selectsong" in compact or compact in ("solo", "select"):
        return "selection"
    if "menu" in compact or compact == "idle":
        return "menu"
    return "other"


def short_beatmap_name(beatmap: dict) -> str:
    # The reference uses just the song title + difficulty on the first line.
    title = str(beatmap.get("titleUnicode") or beatmap.get("title") or "").strip()
    version = str(beatmap.get("version") or "").strip()
    if not title:
        return beatmap_title(beatmap)
    return clip(f"{title} [{version}]" if version else title, 100)


def gameplay_detail_line(beatmap: dict, values: dict) -> str:
    # Line one: +HD [4.93★] Song [Difficulty]
    parts = []
    if values.get("mods"):
        parts.append(values["mods"])

    stars = values.get("stars")
    if stars is not None and stars > 0:
        parts.append(f"[{stars:.2f}★]")

    if values.get("rank") in ("SS", "SSH"):
        parts.append(values["rank"])

    map_name = short_beatmap_name(beatmap)
    if map_name:
        parts.append(map_name)

    return clip(" ".join(parts) or "Playing osu!lazer", 128)


def gameplay_state_line(values: dict) -> str:
    # Line two: 0x | 0.00% | 0pp
    parts = []
    if values.get("combo") is not None:
        parts.append(f"{values['combo']:,}x")

    accuracy = format_accuracy(values.get("accuracy"))
    if accuracy:
        parts.append(accuracy)

    pp = format_pp(values.get("pp"))
    if pp:
        parts.append(pp)

    return clip(" | ".join(parts) or "Playing", 128)


def stats_line(values: dict, include_mods: bool = True) -> str:
    # Compact stats line for results and replay states.
    parts = []
    if values.get("rank") in ("SS", "SSH"):
        parts.append(values["rank"])
    if include_mods and values.get("mods"):
        parts.append(values["mods"])
    stars = values.get("stars")
    if stars is not None and stars > 0:
        parts.append(f"★ {stars:.2f}")
    if values.get("combo") is not None:
        parts.append(f"{values['combo']:,}x")
    acc = format_accuracy(values.get("accuracy"))
    if acc:
        parts.append(acc)
    pp = format_pp(values.get("pp"))
    if pp:
        parts.append(pp)
    return clip(" • ".join(parts), 128)


def beatmap_button(beatmap: dict) -> list | None:
    try:
        set_id = int(beatmap.get("set") or beatmap.get("setId") or 0)
    except (TypeError, ValueError):
        return None
    if set_id <= 0:
        return None
    return [{"label": "Download Map", "url": f"https://osu.ppy.sh/beatmapsets/{set_id}"}]


def add_map_timestamps(activity: dict, beatmap: dict):
    # tosu sends the live position and last-object times in milliseconds.
    live_ms = number_at(beatmap, "time", "live")
    last_ms = number_at(beatmap, "time", "lastObject")
    if live_ms is None or last_ms is None or live_ms < 0 or last_ms <= live_ms:
        return

    now = int(time.time())
    activity["start"] = max(0, now - int(live_ms / 1000))
    activity["end"] = now + max(1, int((last_ms - live_ms) / 1000))


def build_tosu_activity(data: dict) -> tuple[dict | None, str]:
    raw_state = state_name(data)
    family = classify_state(raw_state)
    if family == "closed":
        return None, "closed"

    beatmap = get_beatmap(data)
    has_beatmap_name = bool(beatmap.get("artist") or beatmap.get("artistUnicode") or beatmap.get("title") or beatmap.get("titleUnicode"))
    map_name = beatmap_title(beatmap) if has_beatmap_name else ""
    values = get_live_values(data, use_results=(family in ("results", "replay-results")))
    stars = values.get("stars")

    activity = {
        "activity_type": ActivityType.PLAYING,
        "large_image": DISCORD_IMAGE_ASSET,
        "large_text": beatmap_tooltip(beatmap, stars) if beatmap else DISCORD_IMAGE_TOOLTIP,
    }

    if family == "menu":
        activity.update({"details": "Idle", "state": "Main Menu"})

    elif family == "selection":
        selection_line = map_name or "Choose a beatmap"
        if stars and stars > 0:
            selection_line = f"★ {stars:.2f} • {selection_line}"
        activity.update({
            "details": "Selecting a song",
            "state": clip(selection_line, 128),
        })

    elif family in ("playing", "multiplayer-playing"):
        # Same two-line arrangement as the old osu!Presence:
        # mods + stars + song/difficulty, then combo + accuracy + pp.
        detail_line = gameplay_detail_line(beatmap, values)
        state_line = gameplay_state_line(values)
        if "pause" in raw_state.casefold():
            state_line = clip("Paused | " + state_line, 128)
        if family == "multiplayer-playing":
            state_line = clip("Multiplayer | " + state_line, 128)
        activity.update({
            "details": detail_line,
            "state": state_line,
        })
        add_map_timestamps(activity, beatmap)
        buttons = beatmap_button(beatmap)
        if buttons:
            activity["buttons"] = buttons

    elif family == "results":
        result_bits = stats_line(values)
        activity.update({
            "details": short_beatmap_name(beatmap) or map_name or "After game report",
            "state": clip(f"Results | {result_bits}" if result_bits else "After game report", 128),
        })
        buttons = beatmap_button(beatmap)
        if buttons:
            activity["buttons"] = buttons

    elif family == "replay":
        player = values.get("player") or "another player"
        activity.update({
            "details": map_name or "Watching a replay",
            "state": clip(f"Replay by {player}" + (f" • {stats_line(values)}" if stats_line(values) else ""), 128),
        })

    elif family == "replay-results":
        activity.update({
            "details": "Finished watching a replay",
            "state": clip(map_name + (f" • {stats_line(values)}" if stats_line(values) else ""), 128) or "Replay finished",
        })

    elif family == "multiplayer-selection":
        selection_line = map_name or "Multiplayer"
        if stars and stars > 0:
            selection_line = f"★ {stars:.2f} • {selection_line}"
        activity.update({
            "details": "Selecting a song with friends",
            "state": clip(selection_line, 128),
        })

    elif family == "multiplayer":
        clients = as_list(as_dict(data.get("tourney")).get("clients"))
        client_count = len([client for client in clients if as_dict(client)])
        # Sometimes the state name stays at Multiplayer while a match starts.
        # A state explicitly called Multi Menu is definitely just the lobby.
        is_multi_menu = "menu" in raw_state.casefold()
        is_match = not is_multi_menu and bool(
            number_at(as_dict(data.get("play")), "score")
            or number_at(as_dict(data.get("play")), "combo", "current")
            or (number_at(beatmap, "time", "live") or 0) > 0
        )
        if is_match and map_name:
            activity.update({
                "details": map_name,
                "state": clip("Multiplayer • " + (stats_line(values) or "Playing"), 128),
            })
            add_map_timestamps(activity, beatmap)
            buttons = beatmap_button(beatmap)
            if buttons:
                activity["buttons"] = buttons
        else:
            activity.update({
                "details": "Searching for a lobby",
                "state": f"{client_count} tournament clients" if client_count else "Multiplayer",
            })

    elif family == "editor":
        activity.update({
            "details": "Editing a map",
            "state": map_name or "osu!lazer editor",
        })

    elif family == "direct":
        activity.update({"details": "Downloading songs", "state": "osu!direct"})

    else:
        activity.update({
            "details": map_name or clip(raw_state.title() or "Playing osu!lazer", 128),
            "state": stats_line(values) or "osu!lazer",
        })

    return activity, family


def get_osu_window_title() -> str | None:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    from ctypes import wintypes

    found = []
    enum_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int

    def check_window(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length < 1:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()
        low = title.casefold()
        if low.startswith(OSU_TITLE_PREFIX.casefold()) or low in ("osu!", "osu!lazer"):
            found.append(title)
        return True

    callback = enum_type(check_window)
    user32.EnumWindows(callback, 0)
    if not found:
        return None
    found.sort(key=lambda title: title.casefold() == "osu!", reverse=False)
    return found[0]


def parse_window_title(window_title: str) -> tuple[str | None, str | None]:
    if not window_title:
        return None, None
    if window_title.casefold() in ("osu!", "osu!lazer"):
        return None, None
    if not window_title.casefold().startswith(OSU_TITLE_PREFIX.casefold()):
        return None, None

    map_part = window_title[len(OSU_TITLE_PREFIX):].strip()
    if not map_part:
        return None, None
    if "[" in map_part:
        song_title, diff_raw = map_part.rsplit("[", 1)
        difficulty = diff_raw.removesuffix("]").strip()
    else:
        song_title, difficulty = map_part, ""
    return clip(song_title.strip(), 120), clip(difficulty, 80)


def fetch_beatmap_meta(song_title: str, difficulty: str) -> dict | None:
    query = urllib.parse.urlencode({"q": song_title, "limit": "1"})
    request = urllib.request.Request(
        f"{BEATMAP_API}?{query}",
        headers={"User-Agent": "osuLazerPresence/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=API_TIMEOUT) as response:
            results = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None

    if not isinstance(results, list) or not results:
        return None
    beatmap_set = results[0]
    if not isinstance(beatmap_set, dict):
        return None
    beatmaps = beatmap_set.get("beatmaps") or []
    selected = next((item for item in beatmaps if isinstance(item, dict)
                     and str(item.get("version", "")).casefold() == difficulty.casefold()), None)
    if not selected:
        return None

    try:
        set_id = int(beatmap_set.get("id"))
    except (TypeError, ValueError):
        return None

    return {
        "set_id": set_id,
        "stars": safe_float(selected.get("difficulty_rating"), 0.0) or 0.0,
        "bpm": safe_float(selected.get("bpm"), 0.0) or 0.0,
        "cs": safe_float(selected.get("cs"), 0.0) or 0.0,
        "ar": safe_float(selected.get("ar"), 0.0) or 0.0,
        "od": safe_float(selected.get("accuracy"), 0.0) or 0.0,
        "length": int(safe_float(selected.get("total_length"), 0.0) or 0.0),
    }


def build_title_fallback(window_title: str, metadata_cache: dict) -> tuple[dict | None, str]:
    song_title, difficulty = parse_window_title(window_title or "")
    if song_title is None:
        if window_title and window_title.casefold() in ("osu!", "osu!lazer"):
            return {
                "activity_type": ActivityType.PLAYING,
                "details": "Idle",
                "state": "Main Menu",
                "large_image": DISCORD_IMAGE_ASSET,
                "large_text": DISCORD_IMAGE_TOOLTIP,
            }, "menu-fallback"
        return None, "no-game"

    key = f"{song_title}||{difficulty}"
    if key not in metadata_cache:
        metadata_cache[key] = fetch_beatmap_meta(song_title, difficulty or "")
    meta = metadata_cache[key]

    parts = []
    if meta and meta.get("stars"):
        parts.append(f"★ {meta['stars']:.2f}")
    parts.append(difficulty or "Playing")

    activity = {
        "activity_type": ActivityType.PLAYING,
        "details": clip(f"{song_title} [{difficulty}]" if difficulty else song_title, 128),
        "state": clip(" • ".join(parts), 128),
        "large_image": DISCORD_IMAGE_ASSET,
        "large_text": DISCORD_IMAGE_TOOLTIP,
    }
    if meta and meta.get("set_id"):
        activity["buttons"] = [{
            "label": "Download beatmap",
            "url": f"https://osu.ppy.sh/beatmapsets/{meta['set_id']}",
        }]
    return activity, key


def build_activity(window_title: str | None, metadata_cache: dict, live_data: dict | None = None) -> tuple[dict | None, str]:
    # Live game data wins. Window titles are only the backup plan now.
    if isinstance(live_data, dict) and isinstance(live_data.get("state"), dict):
        return build_tosu_activity(live_data)
    return build_title_fallback(window_title or "", metadata_cache)


def local_data_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", user_data_path().parent))
    folder = base / CONFIG_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def tosu_root_path() -> Path:
    folder = local_data_path() / "tosu"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def tosu_api_snapshot() -> dict | None:
    # HTTP snapshot is useful for checking the process and as a backup to WS.
    request = urllib.request.Request(
        TOSU_HTTP_URL,
        headers={"User-Agent": "osuLazerPresence/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=1.5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if isinstance(payload, dict) and isinstance(payload.get("state"), dict):
            return payload
    except Exception:
        pass
    return None


class TosuProcessManager:
    """Start tosu as a quiet background data provider. No dashboard URL is opened."""

    def __init__(self):
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="tosu-process-manager", daemon=True)
        self.process = None
        self.started_by_us = False
        self.output_file = None

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        process = self.process
        if self.started_by_us and process and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=4)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass
        if self.output_file:
            try:
                self.output_file.close()
            except Exception:
                pass
            self.output_file = None

    def _find_exe(self) -> Path | None:
        root = tosu_root_path()
        try:
            found = list(root.rglob("tosu.exe"))
        except OSError:
            found = []
        found = [item for item in found if item.is_file()]
        if not found:
            return None
        found.sort(key=lambda item: len(item.parts))
        return found[0]

    @staticmethod
    def _safe_extract(archive: Path, destination: Path):
        destination.mkdir(parents=True, exist_ok=True)
        root = destination.resolve()
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                target = (destination / info.filename).resolve()
                if target != root and root not in target.parents:
                    raise RuntimeError("The tosu download contained an unsafe archive path.")
            zf.extractall(destination)

    def _download_latest(self) -> Path:
        root = tosu_root_path()
        write_log("tosu is not running. Downloading the latest official Windows build...")

        request = urllib.request.Request(
            TOSU_RELEASE_API,
            headers={
                "User-Agent": "osuLazerPresence/1.0",
                "Accept": "application/vnd.github+json",
            },
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            release = json.loads(response.read().decode("utf-8"))

        version = str(release.get("tag_name") or release.get("name") or "latest")
        assets = release.get("assets") or []
        candidates = []
        for asset in assets:
            name = str(asset.get("name") or "")
            low = name.casefold()
            url = asset.get("browser_download_url")
            if not url or not low.endswith(".zip"):
                continue
            if "source" in low or "src" in low:
                continue
            if "win" in low or "windows" in low:
                candidates.append((name, url))

        if not candidates:
            names = ", ".join(str(a.get("name") or "?") for a in assets)
            raise RuntimeError(f"Could not find the official Windows ZIP in the latest tosu release. Assets: {names}")

        # Pick the x64 build when release names make that distinction.
        candidates.sort(key=lambda item: ("x64" not in item[0].casefold() and "x86_64" not in item[0].casefold(), item[0].casefold()))
        asset_name, download_url = candidates[0]
        temp_dir = Path(tempfile.mkdtemp(prefix="tosu-download-", dir=str(root)))
        archive_path = temp_dir / asset_name
        stage = temp_dir / "unpacked"
        try:
            download_request = urllib.request.Request(
                download_url,
                headers={"User-Agent": "osuLazerPresence/1.0"},
            )
            with urllib.request.urlopen(download_request, timeout=90) as response, archive_path.open("wb") as output:
                shutil.copyfileobj(response, output)
            self._safe_extract(archive_path, stage)

            exe_list = [item for item in stage.rglob("tosu.exe") if item.is_file()]
            if not exe_list:
                raise RuntimeError("The downloaded tosu ZIP did not contain tosu.exe.")
            exe_list.sort(key=lambda item: len(item.parts))

            version_folder = root / version.replace("/", "_").replace("\\", "_")
            if version_folder.exists():
                shutil.rmtree(version_folder, ignore_errors=True)
            shutil.move(str(stage), str(version_folder))
            relative = exe_list[0].relative_to(stage)
            exe_path = version_folder / relative
            if not exe_path.exists():
                raise RuntimeError("tosu.exe was not found after extraction.")
            write_log(f"Downloaded tosu {version} ({asset_name}).")
            return exe_path
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    @staticmethod
    def _disable_dashboard_startup(exe_path: Path):
        # tosu reads this setting from tosu.env in its working directory.
        # BROWSER=none alone is not enough on every Windows setup.
        config_path = exe_path.parent / "tosu.env"
        try:
            try:
                lines = config_path.read_text(encoding="utf-8-sig").splitlines()
            except FileNotFoundError:
                lines = []

            updated = []
            found = False
            for line in lines:
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in line:
                    key = line.split("=", 1)[0].strip().upper()
                    if key == "OPEN_DASHBOARD_ON_STARTUP":
                        updated.append("OPEN_DASHBOARD_ON_STARTUP=false")
                        found = True
                        continue
                updated.append(line)

            if not found:
                if updated and updated[-1].strip():
                    updated.append("")
                updated.append("# Keep the tosu dashboard closed when launched by osu!Lazer Presence")
                updated.append("OPEN_DASHBOARD_ON_STARTUP=false")

            config_path.write_text("\n".join(updated).rstrip() + "\n", encoding="utf-8")
            write_log("Set OPEN_DASHBOARD_ON_STARTUP=false in tosu.env.")
        except OSError as error:
            write_log(f"Could not update tosu.env to disable the dashboard: {error}")

    def _launch(self, exe_path: Path):
        self._disable_dashboard_startup(exe_path)
        env = os.environ.copy()
        # The env file is the real setting; these are extra hints for launchers.
        env["OPEN_DASHBOARD_ON_STARTUP"] = "false"
        env["BROWSER"] = "none"
        env["CI"] = "true"
        env["ELECTRON_NO_ATTACH_CONSOLE"] = "1"

        startupinfo = None
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0

        log_path = local_data_path() / "tosu-process.log"
        self.output_file = log_path.open("ab")
        self.process = subprocess.Popen(
            [str(exe_path)],
            cwd=str(exe_path.parent),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=self.output_file,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            startupinfo=startupinfo,
        )
        self.started_by_us = True
        write_log("Started tosu in the background. The dashboard is not opened by this app.")

    def _run(self):
        # If tosu is already running, don't start another copy.
        if tosu_api_snapshot() is not None:
            existing_exe = self._find_exe()
            if existing_exe is not None:
                # This only affects the next start; it cannot close a tab already opened.
                self._disable_dashboard_startup(existing_exe)
            write_log("Found an already-running tosu server; using it without launching another copy.")
            return

        while not self.stop_event.is_set():
            try:
                exe_path = self._find_exe()
                if exe_path is None:
                    exe_path = self._download_latest()
                # Create/update the setting BEFORE tosu starts reading its config.
                self._disable_dashboard_startup(exe_path)
                if self.stop_event.is_set():
                    break
                # Someone may have started it while we were downloading. Don't spawn a second copy.
                if tosu_api_snapshot() is not None:
                    write_log("tosu became available during setup; using the existing process.")
                    return
                self._launch(exe_path)

                ready_deadline = time.monotonic() + 45
                while not self.stop_event.is_set() and time.monotonic() < ready_deadline:
                    if self.process and self.process.poll() is not None:
                        raise RuntimeError(f"tosu exited during startup (code {self.process.returncode}). See tosu-process.log.")
                    if tosu_api_snapshot() is not None:
                        write_log("tosu HTTP data endpoint is ready.")
                        return
                    self.stop_event.wait(0.5)

                if self.stop_event.is_set():
                    break
                raise RuntimeError("tosu started but its local JSON endpoint did not become ready within 45 seconds.")
            except Exception as error:
                write_log(f"Could not start tosu: {error}")
                self.stop_event.wait(20)


class TosuLiveReader:
    # The process manager launches tosu. This bit just listens for the live data.
    def __init__(self):
        self.stop_event = threading.Event()
        self.reconnect_event = threading.Event()
        self.lock = threading.Lock()
        self.data = None
        self.updated_at = 0.0
        self.thread = threading.Thread(target=self._run, name="tosu-websocket", daemon=True)
        self.http_thread = threading.Thread(target=self._poll_http, name="tosu-http-fallback", daemon=True)

    def start(self):
        self.thread.start()
        self.http_thread.start()

    def stop(self):
        self.stop_event.set()
        self.reconnect_event.set()

    def reconnect(self):
        self.reconnect_event.set()

    def get_data(self) -> dict | None:
        with self.lock:
            if self.data is None or time.monotonic() - self.updated_at > TOSU_DATA_MAX_AGE:
                return None
            return self.data

    def _store_data(self, payload: dict, source: str):
        if not isinstance(payload, dict) or not isinstance(payload.get("state"), dict):
            return
        with self.lock:
            self.data = payload
            self.updated_at = time.monotonic()

    def _poll_http(self):
        while not self.stop_event.is_set():
            payload = tosu_api_snapshot()
            if payload is not None:
                # WebSocket remains the fast path; HTTP keeps the app working if WS is blocked.
                with self.lock:
                    if self.data is None or time.monotonic() - self.updated_at > 0.35:
                        self.data = payload
                        self.updated_at = time.monotonic()
            self.stop_event.wait(TOSU_HTTP_POLL_GAP)

    def _run(self):
        last_failure_log = 0.0
        was_connected = False
        while not self.stop_event.is_set():
            sock = None
            try:
                sock = websocket.create_connection(TOSU_WS_URL, timeout=2, enable_multithread=True)
                sock.settimeout(1)
                if not was_connected:
                    write_log("Connected to the tosu WebSocket.")
                was_connected = True
                while not self.stop_event.is_set() and not self.reconnect_event.is_set():
                    try:
                        message = sock.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    if not message:
                        break
                    try:
                        payload = json.loads(message)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(payload, dict) and isinstance(payload.get("state"), dict):
                        self._store_data(payload, "websocket")
            except Exception as error:
                # No tosu running? all good, title fallback still works. Don't spam the log.
                was_connected = False
                if time.monotonic() - last_failure_log > 60:
                    write_log(f"tosu WebSocket unavailable: {error}")
                    last_failure_log = time.monotonic()
            finally:
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass

            if self.stop_event.is_set():
                break
            self.reconnect_event.wait(TOSU_RETRY_GAP)
            self.reconnect_event.clear()


class PresenceWorker:
    def __init__(self, get_settings):
        self.get_settings = get_settings
        self.stop_event = threading.Event()
        self.reconnect_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="presence-worker", daemon=True)
        self.live_reader = TosuLiveReader()
        self.tosu_manager = TosuProcessManager()

    def start(self):
        self.tosu_manager.start()
        self.live_reader.start()
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.live_reader.stop()
        self.tosu_manager.stop()

    def reconnect(self):
        self.reconnect_event.set()
        self.live_reader.reconnect()

    def _run(self):
        rpc = None
        rpc_id = ""
        last_activity_key = None
        last_sent_at = 0.0
        metadata_cache = {}
        next_discord_try = 0.0
        last_state_log = None
        last_stats_log = None

        def clear_rpc_activity():
            nonlocal last_activity_key, rpc
            if rpc and last_activity_key is not None:
                try:
                    rpc.clear()
                except Exception:
                    try:
                        rpc.close()
                    except Exception:
                        pass
                    rpc = None
            last_activity_key = None

        def close_rpc(clear=True):
            nonlocal rpc, last_activity_key
            if rpc:
                try:
                    if clear:
                        rpc.clear()
                except Exception:
                    pass
                try:
                    rpc.close()
                except Exception:
                    pass
            rpc = None
            last_activity_key = None

        while not self.stop_event.is_set():
            now = time.monotonic()

            if self.reconnect_event.is_set():
                self.reconnect_event.clear()
                close_rpc()
                last_sent_at = 0.0
                next_discord_try = 0.0

            client_id, enabled = self.get_settings()
            client_id = str(client_id or "").strip()

            if client_id != rpc_id:
                close_rpc()
                rpc_id = client_id
                next_discord_try = 0.0

            if client_id and rpc is None and now >= next_discord_try:
                try:
                    rpc = Presence(client_id)
                    rpc.connect()
                    last_sent_at = 0.0
                except Exception as error:
                    close_rpc(clear=False)
                    next_discord_try = now + DISCORD_RETRY_GAP
                    write_log(f"Discord connection failed: {error}")

            window_title = get_osu_window_title()
            live_data = self.live_reader.get_data()
            if live_data:
                live_state = state_name(live_data)
                live_values = get_live_values(live_data, use_results=(classify_state(live_state) in ("results", "replay-results")))
                stats_signature = (
                    live_state,
                    live_values.get("combo"),
                    live_values.get("accuracy"),
                    live_values.get("pp"),
                    live_values.get("mods"),
                    live_values.get("stars"),
                )
                if stats_signature != last_stats_log:
                    write_log(
                        "tosu data received: "
                        f"state={live_state!r}, combo={live_values.get('combo')!r}, "
                        f"accuracy={live_values.get('accuracy')!r}, pp={live_values.get('pp')!r}, "
                        f"mods={live_values.get('mods')!r}, stars={live_values.get('stars')!r}"
                    )
                    last_stats_log = stats_signature

            if not enabled:
                clear_rpc_activity()
            elif rpc:
                activity, activity_state = build_activity(window_title, metadata_cache, live_data)

                if activity_state != last_state_log:
                    write_log(f"Game state: {activity_state}")
                    last_state_log = activity_state

                if activity is None:
                    clear_rpc_activity()
                else:
                    activity_key = tuple(sorted((key, repr(value)) for key, value in activity.items()))
                    if activity_key != last_activity_key and now - last_sent_at >= DISCORD_UPDATE_GAP:
                        try:
                            rpc.update(**activity)
                            last_activity_key = activity_key
                            last_sent_at = now
                        except Exception as error:
                            write_log(f"Discord update failed: {error}")
                            close_rpc(clear=False)
                            next_discord_try = now + DISCORD_RETRY_GAP

            self.stop_event.wait(CHECK_EVERY)

        close_rpc()


class LazerPresence:
    def __init__(self, mutex_handle=None):
        self.mutex_handle = mutex_handle
        self.config_path = user_data_path() / CONFIG_FILE
        self.config = self.load_config()
        self.enabled = bool(self.config.get("presence_enabled", True))
        self.startup_enabled = self.is_startup_enabled()
        self.exiting = False

        self.icon = pystray.Icon(
            "osulazer-presence",
            self.app_icon(),
            APP_TITLE,
            pystray.Menu(
                pystray.MenuItem(
                    "Enable Rich Presence", self.toggle_presence,
                    checked=lambda item: self.enabled,
                ),
                pystray.MenuItem("Reconnect", self.reconnect),
                pystray.MenuItem(
                    "Start with Windows", self.toggle_startup,
                    checked=lambda item: self.startup_enabled,
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit", self.exit_app),
            ),
        )
        self.worker = PresenceWorker(self.worker_settings)

    def load_config(self):
        defaults = {
            "discord_client_id": DEFAULT_DISCORD_CLIENT_ID,
            "presence_enabled": True,
        }
        try:
            loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                defaults.update(loaded)
        except (OSError, json.JSONDecodeError):
            pass
        return defaults

    def save_config(self):
        try:
            self.config["presence_enabled"] = self.enabled
            self.config_path.write_text(json.dumps(self.config, indent=2), encoding="utf-8")
            return True
        except OSError:
            return False

    def worker_settings(self):
        return self.config.get("discord_client_id", ""), self.enabled

    @staticmethod
    def app_icon():
        # Tray pixels are tiny, so use the simple logo, not the detailed one.
        for filename in ("osu_presence_tray.png", "osu_presence.png"):
            icon_path = resource_path(filename)
            if icon_path.exists():
                return Image.open(icon_path).convert("RGBA").resize(
                    (64, 64), Image.Resampling.LANCZOS
                )

        # whoops, no png? tiny fallback circle then.
        image = Image.new("RGBA", (64, 64), (236, 96, 164, 255))
        draw = ImageDraw.Draw(image)
        draw.ellipse((2, 2, 62, 62), outline="white", width=4)
        draw.text((7, 22), "osu!", fill="white")
        return image

    def toggle_presence(self, icon, item):
        self.enabled = not self.enabled
        self.save_config()
        self.icon.update_menu()

    def reconnect(self, icon, item):
        self.worker.reconnect()

    def is_startup_enabled(self):
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                for name in ("OsuLazerPresence", "OsuPresence"):
                    try:
                        winreg.QueryValueEx(key, name)
                        return True
                    except OSError:
                        pass
        except OSError:
            pass
        return False

    def set_startup(self, enabled):
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE
            ) as key:
                if enabled:
                    if getattr(sys, "frozen", False):
                        command = f'"{sys.executable}"'
                    else:
                        command = f'"{sys.executable}" "{Path(__file__).resolve()}"'
                    winreg.SetValueEx(key, "OsuLazerPresence", 0, winreg.REG_SZ, command)

                # Clean up the old startup name so it doesn't launch twice.
                try:
                    winreg.DeleteValue(key, "OsuPresence")
                except FileNotFoundError:
                    pass

                if not enabled:
                    try:
                        winreg.DeleteValue(key, "OsuLazerPresence")
                    except FileNotFoundError:
                        pass

            self.startup_enabled = enabled
            self.icon.update_menu()
        except OSError:
            self.startup_enabled = self.is_startup_enabled()
            self.icon.update_menu()

    def toggle_startup(self, icon, item):
        self.set_startup(not self.startup_enabled)

    def exit_app(self, icon, item):
        if self.exiting:
            return
        self.exiting = True
        self.save_config()
        self.worker.stop()
        self.icon.stop()
        if self.worker.thread.is_alive():
            self.worker.thread.join(timeout=3)
        if self.worker.live_reader.thread.is_alive():
            self.worker.live_reader.thread.join(timeout=2)
        if self.worker.live_reader.http_thread.is_alive():
            self.worker.live_reader.http_thread.join(timeout=2)
        if self.mutex_handle:
            close_mutex(self.mutex_handle)
            self.mutex_handle = None

    def run(self):
        self.worker.start()
        self.icon.run()


def write_log(message: str):
    try:
        log_file = user_data_path() / "app.log"
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with log_file.open("a", encoding="utf-8") as file:
            file.write(f"[{stamp}] {message}\n")
    except Exception:
        pass


def close_mutex(handle):
    if not handle:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        kernel32.CloseHandle(handle)
    except Exception:
        pass


def take_mutex():
    # HANDLE is a pointer on 64-bit Windows. ctypes' default int return gets mangled otherwise.
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, "Local\\OsuLazerPresence_SingleInstance")
    error_code = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error_code)
    return handle, error_code == 183


def main():
    if os.name != "nt":
        return 1

    write_log("Launch requested.")
    mutex = None
    try:
        mutex, already_running = take_mutex()
        if already_running:
            write_log("Another instance already owns the mutex; exiting this launch.")
            close_mutex(mutex)
            return 0

        write_log("Mutex acquired. Creating tray app.")
        app = LazerPresence(mutex)
        write_log("Tray app created. Starting notification-area icon.")
        app.run()
        write_log("Tray app stopped normally.")
        return 0
    except Exception:
        error_text = traceback.format_exc()
        write_log("STARTUP ERROR:\n" + error_text)
        try:
            (user_data_path() / "startup-error.txt").write_text(error_text, encoding="utf-8")
        except Exception:
            pass
        close_mutex(mutex)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
