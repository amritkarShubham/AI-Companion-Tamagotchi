#!/usr/bin/env python3
"""
Companion Laptop Agent - Linux
Tracks: active windows, browser activity, audio, camera, doom-scrolling
Runs as a background daemon and sends telemetry to the companion backend.
"""

import asyncio
import json
import time
import subprocess
import threading
import logging
import os
import sys
import signal
from datetime import datetime, timedelta
from pathlib import Path
from collections import defaultdict

# --- Configuration ---
CONFIG = {
    "backend_url": "http://localhost:8000",
    "device_id": "laptop",
    "telemetry_interval": 30,       # seconds between telemetry pushes
    "snapshot_interval": 5,          # seconds between window/activity snapshots
    "audio_check_interval": 10,      # seconds between audio level checks
    "camera_check_interval": 60,     # seconds between camera snapshots
    "doomscroll_threshold": 120,     # seconds on a scroll-site before flagging
    "log_file": Path.home() / ".companion" / "laptop_agent.log",
    "state_file": Path.home() / ".companion" / "laptop_state.json",
}

DISTRACTION_SITES = [
    "youtube.com", "reddit.com", "twitter.com", "x.com", "instagram.com",
    "facebook.com", "tiktok.com", "twitch.tv", "9gag.com", "buzzfeed.com",
    "netflix.com", "primevideo.com", "hulu.com",
]

DOOM_SCROLL_APPS = [
    "reddit", "twitter", "instagram", "youtube", "firefox", "chromium", "brave"
]

PRODUCTIVE_APPS = [
    "code", "vim", "nvim", "emacs", "terminal", "alacritty", "kitty",
    "libreoffice", "gimp", "inkscape", "blender", "slack", "notion"
]

# Setup logging
Path(CONFIG["log_file"]).parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(CONFIG["log_file"]),
        logging.StreamHandler(sys.stdout)
    ]
)
log = logging.getLogger("laptop_agent")


# ─────────────────────────────────────────────
#  TRACKERS
# ─────────────────────────────────────────────

class WindowTracker:
    """Tracks the currently active window and app."""

    def get_active_window(self) -> dict:
        try:
            # Works on X11 (most Linux desktops)
            win_id = subprocess.check_output(
                ["xdotool", "getactivewindow"], stderr=subprocess.DEVNULL
            ).decode().strip()
            title = subprocess.check_output(
                ["xdotool", "getwindowname", win_id], stderr=subprocess.DEVNULL
            ).decode().strip()
            pid = subprocess.check_output(
                ["xdotool", "getwindowpid", win_id], stderr=subprocess.DEVNULL
            ).decode().strip()
            proc = subprocess.check_output(
                ["ps", "-p", pid, "-o", "comm="], stderr=subprocess.DEVNULL
            ).decode().strip()
            return {"title": title, "process": proc, "pid": pid, "ok": True}
        except Exception:
            try:
                # Wayland fallback via hyprctl
                result = subprocess.check_output(
                    ["hyprctl", "activewindow", "-j"], stderr=subprocess.DEVNULL
                ).decode()
                data = json.loads(result)
                return {
                    "title": data.get("title", ""),
                    "process": data.get("class", ""),
                    "pid": str(data.get("pid", "")),
                    "ok": True
                }
            except Exception as e:
                return {"title": "", "process": "", "pid": "", "ok": False, "error": str(e)}


class BrowserTracker:
    """
    Reads browser tab info via:
    - Firefox: parse recovery JSON
    - Chromium/Chrome: parse Last Session / Current Session (LevelDB)
    Falls back to window title parsing if direct access fails.
    """

    FIREFOX_PROFILE = Path.home() / ".mozilla" / "firefox"
    CHROMIUM_PROFILE = Path.home() / ".config" / "chromium" / "Default"
    CHROME_PROFILE = Path.home() / ".config" / "google-chrome" / "Default"
    BRAVE_PROFILE = Path.home() / ".config" / "BraveSoftware" / "Brave-Browser" / "Default"

    def _get_firefox_tabs(self) -> list:
        try:
            # Find the most recently modified recovery.jsonlz4
            profiles = list(self.FIREFOX_PROFILE.glob("*.default*"))
            if not profiles:
                return []
            recovery = profiles[0] / "sessionstore-backups" / "recovery.jsonlz4"
            if not recovery.exists():
                # try plain json backup
                recovery = profiles[0] / "sessionstore.jsonlz4"
            if not recovery.exists():
                return []
            # decompress lz4 (requires python-lz4 or mozlz4a tool)
            try:
                import mozlz4a
                with open(recovery, "rb") as f:
                    data = json.loads(mozlz4a.decompress(f.read()))
                tabs = []
                for window in data.get("windows", []):
                    for tab in window.get("tabs", []):
                        entries = tab.get("entries", [])
                        if entries:
                            last = entries[-1]
                            tabs.append({
                                "url": last.get("url", ""),
                                "title": last.get("title", ""),
                                "browser": "firefox"
                            })
                return tabs
            except ImportError:
                return []
        except Exception:
            return []

    def get_active_url_from_title(self, window_title: str, process: str) -> str:
        """Parse URL from window title as a fallback (many browsers show title - URL)."""
        if not window_title:
            return ""
        # Common pattern: "Page Title - Browser Name"
        for sep in [" — ", " - "]:
            parts = window_title.rsplit(sep, 1)
            if len(parts) > 1:
                return parts[0].strip()
        return window_title

    def classify_url(self, url: str) -> dict:
        url_lower = url.lower()
        is_distraction = any(site in url_lower for site in DISTRACTION_SITES)
        return {
            "url": url,
            "is_distraction": is_distraction,
            "site": next((s for s in DISTRACTION_SITES if s in url_lower), None)
        }

    def get_current_browser_info(self, window_title: str, process: str) -> dict:
        tabs = self._get_firefox_tabs()
        if tabs:
            # Find the active tab matching the window title
            for tab in tabs:
                if tab["title"] and tab["title"][:30] in window_title:
                    return self.classify_url(tab["url"])
        # fallback
        url_guess = self.get_active_url_from_title(window_title, process)
        return self.classify_url(url_guess)


class AudioMonitor:
    """
    Detects ambient sound levels and speech using PulseAudio/PipeWire.
    Flags: silence, music, speech, video-watching.
    """

    def get_audio_level(self) -> dict:
        try:
            # Use pactl to check if any sink-input is active (something playing audio)
            result = subprocess.check_output(
                ["pactl", "list", "sink-inputs"], stderr=subprocess.DEVNULL
            ).decode()
            active_streams = result.count("Sink Input #")
            apps_playing = []
            for line in result.split("\n"):
                if "application.name" in line.lower():
                    app = line.split("=")[-1].strip().strip('"')
                    apps_playing.append(app)
            return {
                "active_streams": active_streams,
                "apps_playing": apps_playing,
                "is_playing_audio": active_streams > 0
            }
        except Exception as e:
            return {"active_streams": 0, "apps_playing": [], "is_playing_audio": False, "error": str(e)}

    def get_mic_activity(self) -> dict:
        """Check if microphone is actively being recorded (meeting indicator)."""
        try:
            result = subprocess.check_output(
                ["pactl", "list", "source-outputs"], stderr=subprocess.DEVNULL
            ).decode()
            active = result.count("Source Output #")
            return {"mic_active": active > 0, "source_count": active}
        except Exception:
            return {"mic_active": False, "source_count": 0}


class CameraMonitor:
    """
    Takes periodic low-res camera snapshots and classifies scene context.
    Uses OpenCV for capture. Scene tags: at_desk, away, dark, bright.
    Does NOT store images — only metadata/tags are sent to backend.
    """

    def capture_scene_tags(self) -> dict:
        try:
            import cv2
            import numpy as np
            cap = cv2.VideoCapture(0)
            if not cap.isOpened():
                return {"available": False}
            ret, frame = cap.read()
            cap.release()
            if not ret:
                return {"available": True, "captured": False}

            # Basic scene analysis - no image stored
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            brightness = float(np.mean(gray))
            has_face = False

            try:
                face_cascade = cv2.CascadeClassifier(
                    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
                )
                faces = face_cascade.detectMultiScale(gray, 1.1, 4)
                has_face = len(faces) > 0
            except Exception:
                pass

            return {
                "available": True,
                "captured": True,
                "brightness": brightness,
                "scene": "dark" if brightness < 40 else "bright" if brightness > 200 else "normal",
                "person_present": has_face,
                "timestamp": datetime.now().isoformat()
            }
        except ImportError:
            return {"available": False, "reason": "opencv not installed"}
        except Exception as e:
            return {"available": False, "error": str(e)}


class DoomScrollDetector:
    """
    Tracks time spent on distraction/scroll sites and social media apps.
    Fires alerts when thresholds are crossed.
    """

    def __init__(self):
        self.site_timers: dict[str, float] = defaultdict(float)  # site -> total seconds today
        self.current_site: str | None = None
        self.current_site_start: float | None = None
        self.session_start = time.time()

    def update(self, browser_info: dict, window_info: dict) -> dict | None:
        now = time.time()
        site = browser_info.get("site")
        process = window_info.get("process", "").lower()

        # Check for gaming/doom apps by process name
        is_doom_app = any(d in process for d in DOOM_SCROLL_APPS)
        active_key = site or (process if is_doom_app else None)

        if active_key != self.current_site:
            # Close out previous session
            if self.current_site and self.current_site_start:
                elapsed = now - self.current_site_start
                self.site_timers[self.current_site] += elapsed
            self.current_site = active_key
            self.current_site_start = now if active_key else None

        if self.current_site and self.current_site_start:
            current_session = now - self.current_site_start
            total_today = self.site_timers[self.current_site] + current_session
            if current_session > CONFIG["doomscroll_threshold"]:
                return {
                    "alert": "doom_scroll",
                    "site": self.current_site,
                    "current_session_minutes": round(current_session / 60, 1),
                    "total_today_minutes": round(total_today / 60, 1),
                }
        return None

    def get_summary(self) -> dict:
        now = time.time()
        timers = dict(self.site_timers)
        if self.current_site and self.current_site_start:
            timers[self.current_site] = timers.get(self.current_site, 0) + (now - self.current_site_start)
        return {
            "distraction_time_by_site": {k: round(v / 60, 1) for k, v in timers.items()},
            "total_distraction_minutes": round(sum(timers.values()) / 60, 1)
        }


class AppTimeTracker:
    """Tracks time spent per application during the current session."""

    def __init__(self):
        self.app_times: dict[str, float] = defaultdict(float)
        self.current_app: str | None = None
        self.current_app_start: float | None = None
        self.session_start = time.time()

    def update(self, process: str):
        now = time.time()
        if process != self.current_app:
            if self.current_app and self.current_app_start:
                self.app_times[self.current_app] += now - self.current_app_start
            self.current_app = process
            self.current_app_start = now

    def get_summary(self) -> dict:
        now = time.time()
        times = dict(self.app_times)
        if self.current_app and self.current_app_start:
            times[self.current_app] = times.get(self.current_app, 0) + (now - self.current_app_start)

        sorted_apps = sorted(times.items(), key=lambda x: x[1], reverse=True)
        productive = sum(v for k, v in times.items() if any(p in k.lower() for p in PRODUCTIVE_APPS))
        total = sum(times.values())

        return {
            "app_time_minutes": {k: round(v / 60, 1) for k, v in sorted_apps[:15]},
            "productive_minutes": round(productive / 60, 1),
            "total_tracked_minutes": round(total / 60, 1),
            "focus_score": round((productive / total * 100) if total > 0 else 0, 1)
        }


# ─────────────────────────────────────────────
#  TELEMETRY COLLECTOR & SENDER
# ─────────────────────────────────────────────

class TelemetrySender:
    """Sends collected telemetry to the companion backend."""

    def __init__(self, backend_url: str, device_id: str):
        self.backend_url = backend_url
        self.device_id = device_id
        self._queue: list[dict] = []

    def queue(self, payload: dict):
        payload["device_id"] = self.device_id
        payload["timestamp"] = datetime.now().isoformat()
        self._queue.append(payload)

    def flush(self):
        if not self._queue:
            return
        batch = list(self._queue)
        self._queue.clear()
        try:
            import urllib.request
            data = json.dumps({"events": batch}).encode()
            req = urllib.request.Request(
                f"{self.backend_url}/telemetry",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                log.info(f"Telemetry flushed: {len(batch)} events → {resp.status}")
        except Exception as e:
            log.warning(f"Telemetry send failed: {e} — events held in queue")
            self._queue = batch + self._queue  # put back

    def save_local(self, payload: dict):
        """Always save a local copy regardless of backend availability."""
        state_path = CONFIG["state_file"]
        try:
            existing = []
            if state_path.exists():
                with open(state_path) as f:
                    existing = json.load(f)
            existing.append(payload)
            # Keep last 1000 events locally
            existing = existing[-1000:]
            with open(state_path, "w") as f:
                json.dump(existing, f, indent=2)
        except Exception as e:
            log.warning(f"Local save failed: {e}")


# ─────────────────────────────────────────────
#  MAIN AGENT LOOP
# ─────────────────────────────────────────────

class LaptopAgent:

    def __init__(self):
        self.window_tracker = WindowTracker()
        self.browser_tracker = BrowserTracker()
        self.audio_monitor = AudioMonitor()
        self.camera_monitor = CameraMonitor()
        self.doom_detector = DoomScrollDetector()
        self.app_tracker = AppTimeTracker()
        self.sender = TelemetrySender(CONFIG["backend_url"], CONFIG["device_id"])

        self.last_telemetry_push = time.time()
        self.last_audio_check = 0
        self.last_camera_check = 0
        self.running = True

        self._latest_audio = {}
        self._latest_camera = {}

        signal.signal(signal.SIGINT, self._shutdown)
        signal.signal(signal.SIGTERM, self._shutdown)

    def _shutdown(self, *args):
        log.info("Shutting down laptop agent...")
        self.running = False

    def _audio_loop(self):
        """Runs audio monitoring in a background thread."""
        while self.running:
            self._latest_audio = {
                "audio": self.audio_monitor.get_audio_level(),
                "mic": self.audio_monitor.get_mic_activity()
            }
            time.sleep(CONFIG["audio_check_interval"])

    def _camera_loop(self):
        """Runs camera monitoring in a background thread."""
        while self.running:
            self._latest_camera = self.camera_monitor.capture_scene_tags()
            time.sleep(CONFIG["camera_check_interval"])

    def run(self):
        log.info("🤖 Companion Laptop Agent starting...")

        # Start background sensor threads
        threading.Thread(target=self._audio_loop, daemon=True).start()
        threading.Thread(target=self._camera_loop, daemon=True).start()

        log.info(f"Sending telemetry to: {CONFIG['backend_url']}")
        log.info(f"State saved locally to: {CONFIG['state_file']}")

        tick = 0
        while self.running:
            try:
                self._tick(tick)
            except Exception as e:
                log.error(f"Tick error: {e}")
            tick += 1
            time.sleep(CONFIG["snapshot_interval"])

    def _tick(self, tick: int):
        now = time.time()

        # 1. Get active window
        win = self.window_tracker.get_active_window()
        process = win.get("process", "")
        title = win.get("title", "")

        # 2. Update app time
        self.app_tracker.update(process)

        # 3. Browser info
        browser_info = {}
        browser_processes = ["firefox", "chromium", "chrome", "brave", "opera", "vivaldi"]
        if any(b in process.lower() for b in browser_processes):
            browser_info = self.browser_tracker.get_current_browser_info(title, process)

        # 4. Check doom scroll
        doom_alert = self.doom_detector.update(browser_info, win)
        if doom_alert:
            log.warning(f"🚨 Doom scroll alert: {doom_alert}")
            self.sender.queue({"type": "alert", "subtype": "doom_scroll", **doom_alert})

        # 5. Log meeting detection (mic active)
        mic_info = self._latest_audio.get("mic", {})
        if mic_info.get("mic_active"):
            log.info("🎙️ Microphone active — likely in a meeting")

        # 6. Push full telemetry every interval
        if now - self.last_telemetry_push >= CONFIG["telemetry_interval"]:
            payload = self._build_telemetry(win, browser_info)
            self.sender.queue(payload)
            self.sender.save_local(payload)
            self.sender.flush()
            self.last_telemetry_push = now
            log.info(f"📡 Telemetry: app={process[:20]} | focus={payload['app_summary']['focus_score']}% | distraction={payload['doom_summary']['total_distraction_minutes']}min")

    def _build_telemetry(self, win: dict, browser_info: dict) -> dict:
        return {
            "type": "telemetry",
            "active_window": {
                "title": win.get("title", "")[:100],  # truncate for privacy
                "process": win.get("process", ""),
            },
            "browser": browser_info,
            "audio": self._latest_audio,
            "camera": self._latest_camera,
            "app_summary": self.app_tracker.get_summary(),
            "doom_summary": self.doom_detector.get_summary(),
        }


if __name__ == "__main__":
    agent = LaptopAgent()
    agent.run()
