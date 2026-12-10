from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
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

DISCORD_IMAGE_ASSET = "osu-icon"
DISCORD_IMAGE_TOOLTIP = "osu!lazer"
BEATMAP_API = "https://catboy.best/api/v2/search"
OSU_TITLE_PREFIX = "osu! - "
TOSU_WS_URL = "ws://127.0.0.1:24050/websocket/v2"

CHECK_WINDOW_EVERY = 0.25
DISCORD_RETRY_GAP = 5
DISCORD_UPDATE_GAP = 4.0  # don't annoy Discord RPC rate limiter
TOSU_RETRY_GAP = 2.0
TOSU_DATA_MAX_AGE = 4.0
API_TIMEOUT = 8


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


def safe_float(value: object, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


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
    if not window_title or not window_title.casefold().startswith(OSU_TITLE_PREFIX.casefold()):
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
        headers={"User-Agent": "OsuLazerPresence/1.0"},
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

    set_id = beatmap_set.get("id")
    beatmaps = beatmap_set.get("beatmaps") or []
    if not beatmaps:
        return None

    selected = next(
        (item for item in beatmaps
         if isinstance(item, dict) and str(item.get("version", "")).casefold() == difficulty.casefold()),
        None,
    )
    if selected is None:
        return None

    try:
        beatmap_id = int(selected.get("id"))
        set_id = int(set_id)
    except (TypeError, ValueError):
        return None

    return {
        "beatmap_id": beatmap_id,
        "cover_url": f"https://assets.ppy.sh/beatmaps/{set_id}/covers/list.jpg",
        "stars": safe_float(selected.get("difficulty_rating")),
        "bpm": safe_float(selected.get("bpm")),
        "cs": safe_float(selected.get("cs")),
        "ar": safe_float(selected.get("ar")),
        "od": safe_float(selected.get("accuracy")),
        "length_secs": int(safe_float(selected.get("total_length"))),
        "mode": str(selected.get("mode") or "osu"),
    }


def nested_number(data: dict, *path: str) -> float | None:
    value = data
    for part in path:
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def mod_name(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("acronym") or value.get("shortName") or ""
    elif isinstance(value, list):
        names = [mod_name(item) for item in value]
        return ", ".join(dict.fromkeys(name for name in names if name))

    name = str(value or "").strip()
    if not name or name.casefold() in ("none", "nomod", "no mod"):
        return ""
    return name.replace(" + ", ", ")


def get_live_mods(data: dict) -> str:
    play = data.get("play") or {}
    own_mods = mod_name(play.get("mods"))

    client_mods = []
    tourney = data.get("tourney") or {}
    clients = tourney.get("clients") or []
    if isinstance(clients, list):
        for index, client in enumerate(clients):
            if not isinstance(client, dict):
                continue
            client_play = client.get("play") or {}
            mods = mod_name(client_play.get("mods"))
            if not mods:
                continue
            user = (client.get("user") or {}).get("name") if isinstance(client.get("user"), dict) else ""
            team = str(client.get("team") or "").upper()
            who = clip(user or team or f"P{index + 1}", 12)
            client_mods.append(f"{who}: {mods}")

    if client_mods:
        return clip(" | ".join(dict.fromkeys(client_mods)), 58)
    return clip(own_mods, 58)


def get_live_stats(data: dict) -> dict:
    state_obj = data.get("state") or {}
    state_name = str(state_obj.get("name") or "").casefold()
    is_playing = any(word in state_name for word in ("play", "pause"))

    play = data.get("play") or {}
    results = data.get("resultsScreen") or {}
    use_results = "result" in state_name
    source = results if use_results else play

    combo = None
    if use_results:
        combo = nested_number(source, "maxCombo")
    else:
        combo = nested_number(source, "combo", "current")

    accuracy = nested_number(source, "accuracy")
    if accuracy is not None and 0 < accuracy < 1:
        accuracy *= 100

    if not is_playing and not use_results:
        combo = None
        accuracy = None

    mods = mod_name(source.get("mods")) or get_live_mods(data)
    stars = nested_number(data, "beatmap", "stats", "stars", "live")
    if not stars:
        stars = nested_number(data, "beatmap", "stats", "stars", "total")

    return {
        "combo": int(combo) if combo is not None else None,
        "accuracy": accuracy,
        "mods": mods,
        "stars": stars,
        "playing": is_playing,
        "state": state_name,
    }


def metadata_tooltip(meta: dict | None, stars: float | None) -> str:
    parts = []
    if stars is not None and stars > 0:
        parts.append(f"★ {stars:.2f}")
    if meta:
        parts.extend([
            f"{meta['bpm']:.0f} BPM",
            f"CS {meta['cs']:.1f}",
            f"AR {meta['ar']:.1f}",
            f"OD {meta['od']:.1f}",
        ])
    return clip(" • ".join(parts) or DISCORD_IMAGE_TOOLTIP, 128)


def build_activity(window_title: str, metadata_cache: dict, live_data: dict | None = None) -> tuple[dict, str]:
    song_title, difficulty = parse_window_title(window_title)
    live = get_live_stats(live_data) if isinstance(live_data, dict) else {}
    beatmap = live_data.get("beatmap", {}) if isinstance(live_data, dict) else {}

    if not song_title and isinstance(beatmap, dict):
        artist = str(beatmap.get("artist") or "").strip()
        title = str(beatmap.get("title") or "").strip()
        version = str(beatmap.get("version") or "").strip()
        if artist or title:
            song_title = clip(f"{artist} - {title}" if artist else title, 120)
            difficulty = clip(version, 80)

    if song_title is None:
        return {
            "activity_type": ActivityType.PLAYING,
            "details": "In Main Menu",
            "state": "Selecting beatmap",
            "large_image": DISCORD_IMAGE_ASSET,
            "large_text": DISCORD_IMAGE_TOOLTIP,
        }, "menu"

    cache_key = f"{song_title}||{difficulty}"
    if cache_key not in metadata_cache:
        metadata_cache[cache_key] = fetch_beatmap_meta(song_title, difficulty or "")
    meta = metadata_cache[cache_key]

    stars = live.get("stars") if live.get("stars") else None
    if stars is None and meta and meta.get("stars"):
        stars = meta["stars"]

    state_parts = []
    if stars is not None and stars > 0:
        state_parts.append(f"★ {stars:.2f}")
    if live.get("playing") or live.get("state") == "resultsscreen":
        if live.get("accuracy") is not None:
            state_parts.append(f"{live['accuracy']:.2f}%")
        if live.get("combo") is not None:
            state_parts.append(f"{live['combo']:,}x")
    if live.get("mods"):
        state_parts.append(live["mods"])

    if not state_parts:
        state_parts.append(difficulty or "Playing")

    details = clip(f"{song_title} [{difficulty}]" if difficulty else song_title, 128)
    activity = {
        "activity_type": ActivityType.PLAYING,
        "details": details,
        "state": clip(" • ".join(state_parts), 128),
        "large_image": DISCORD_IMAGE_ASSET,
        "large_text": metadata_tooltip(meta, stars),
    }

    map_time_ms = nested_number(beatmap, "time", "live") if isinstance(beatmap, dict) else None
    if meta and meta.get("length_secs", 0) > 0 and map_time_ms is not None and map_time_ms > 0:
        started = int(time.time() - (map_time_ms / 1000))
        activity["start"] = started
        activity["end"] = started + int(meta["length_secs"])

    return activity, cache_key


class TosuLiveReader:
    def __init__(self):
        self.stop_event = threading.Event()
        self.reconnect_event = threading.Event()
        self.lock = threading.Lock()
        self.data = None
        self.updated_at = 0.0
        self.thread = threading.Thread(target=self._run, name="tosu-websocket", daemon=True)

    def start(self):
        self.thread.start()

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

    def _run(self):
        while not self.stop_event.is_set():
            sock = None
            try:
                sock = websocket.create_connection(TOSU_WS_URL, timeout=1, enable_multithread=True)
                sock.settimeout(1)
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

                    if isinstance(payload, dict):
                        with self.lock:
                            self.data = payload
                            self.updated_at = time.monotonic()
            except Exception:
                pass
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

    def start(self):
        self.live_reader.start()
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.live_reader.stop()

    def reconnect(self):
        self.reconnect_event.set()
        self.live_reader.reconnect()

    def _run(self):
        rpc = None
        rpc_id = ""
        last_window_title = object()
        last_activity_key = None
        last_sent_at = 0.0
        metadata_cache = {}
        next_discord_try = 0.0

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
                last_window_title = object()
                next_discord_try = 0

            client_id, enabled = self.get_settings()
            client_id = str(client_id or "").strip()

            if client_id != rpc_id:
                close_rpc()
                rpc_id = client_id
                next_discord_try = 0

            if client_id and rpc is None and now >= next_discord_try:
                try:
                    rpc = Presence(client_id)
                    rpc.connect()
                except Exception:
                    close_rpc(clear=False)
                    next_discord_try = now + DISCORD_RETRY_GAP

            window_title = get_osu_window_title()

            if not enabled:
                if rpc and last_activity_key is not None:
                    try:
                        rpc.clear()
                    except Exception:
                        close_rpc(clear=False)
                        next_discord_try = now + DISCORD_RETRY_GAP
                    last_activity_key = None
            elif rpc and window_title is None:
                if last_window_title is not None and last_activity_key is not None:
                    try:
                        rpc.clear()
                    except Exception:
                        close_rpc(clear=False)
                        next_discord_try = now + DISCORD_RETRY_GAP
                    last_activity_key = None
            elif rpc and window_title is not None:
                live_data = self.live_reader.get_data()
                activity, _ = build_activity(window_title, metadata_cache, live_data)
                activity_key = tuple(sorted((key, str(value)) for key, value in activity.items()))

                if activity_key != last_activity_key and now - last_sent_at >= DISCORD_UPDATE_GAP:
                    try:
                        rpc.update(**activity)
                        last_activity_key = activity_key
                        last_sent_at = now
                    except Exception:
                        close_rpc(clear=False)
                        next_discord_try = now + DISCORD_RETRY_GAP

            last_window_title = window_title
            self.stop_event.wait(CHECK_WINDOW_EVERY)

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
        for filename in ("osu_presence_tray.png", "osu_presence.png"):
            icon_path = resource_path(filename)
            if icon_path.exists():
                return Image.open(icon_path).convert("RGBA").resize(
                    (64, 64), Image.Resampling.LANCZOS
                )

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

