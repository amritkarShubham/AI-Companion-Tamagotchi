# 🤖 Companion AI — Agent System

> Your persistent AI life companion. Observes your laptop and phone, learns your patterns, and nudges you toward better habits.

---

## Architecture

```
┌─────────────────────┐     ┌─────────────────────┐
│   Laptop Agent      │     │   Android Agent      │
│   (Linux Python)    │     │   (Termux Python)    │
│                     │     │                      │
│ • Active window     │     │ • App usage/screen   │
│ • Browser activity  │     │ • Doom-scroll apps   │
│ • Audio monitoring  │     │ • Ambient audio      │
│ • Camera scene      │     │ • Camera scene       │
│ • Doom-scroll       │     │ • Location context   │
└────────┬────────────┘     └──────────┬───────────┘
         │  HTTP POST /telemetry       │
         └──────────────┬─────────────┘
                        ▼
              ┌─────────────────────┐
              │   Companion Brain   │
              │   (FastAPI Backend) │
              │                     │
              │ • Telemetry store   │
              │ • AI nudge engine   │
              │ • Daily summaries   │
              │ • Behavior baseline │
              └─────────────────────┘
```

---

## Quickstart

### 1. Start the Backend Brain

```bash
cd backend/
pip install -r requirements.txt

# Set your AI API key (pick one):
export ANTHROPIC_API_KEY=sk-ant-...    # Claude (recommended)
export OPENAI_API_KEY=sk-...           # OpenAI
# Or install Ollama for fully local: https://ollama.ai

python backend.py
# → Running on http://0.0.0.0:8000
```

### 2. Start the Laptop Agent (Linux)

```bash
cd laptop_agent/
chmod +x setup.sh && ./setup.sh    # installs deps + systemd service
python agent.py                     # or run directly
```

**Dependencies auto-installed:** `xdotool`, `pulseaudio-utils`, `python-opencv`

For Wayland (GNOME/KDE): install `hyprctl` or your compositor's equivalent.

### 3. Start the Android Agent (Termux)

```bash
# On your Android phone, in Termux:
cd android_agent/
chmod +x setup.sh && ./setup.sh
python agent.py
```

**Required Android setup:**
- Install **Termux** from F-Droid (not Play Store)
- Install **Termux:API** from F-Droid  
- Grant: Microphone, Camera, Location, Usage Access permissions to Termux

---

## API Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `GET /` | GET | Health check |
| `POST /telemetry` | POST | Receive agent events |
| `GET /state` | GET | Current device states |
| `GET /daily-summary` | GET | AI-generated daily summary |
| `GET /insights` | GET | Latest behavioral insights |
| `GET /nudges` | GET | History of AI nudges |
| `POST /ask` | POST | Ask companion a question |

### Ask your companion:
```bash
curl -X POST http://localhost:8000/ask \
  -H "Content-Type: application/json" \
  -d '{"question": "How has my focus been today?"}'
```

---

## What Gets Tracked

### Laptop
| Signal | How | Privacy |
|---|---|---|
| Active window/app | `xdotool` | Title truncated to 100 chars |
| Browser URLs | Firefox session JSON | URL pattern only |
| Audio output | PulseAudio sink-inputs | App names only, no recording |
| Mic activity | PulseAudio source-outputs | On/off boolean only |
| Camera scene | OpenCV capture | Brightness + face present boolean. **No images stored.** |
| App time | Process tracking | Aggregated minutes per app |

### Android
| Signal | How | Privacy |
|---|---|---|
| Current app | Termux:API | Package name + label |
| Screen time by app | `termux-app-usage` | Aggregated minutes |
| Ambient audio | Short 3s recording | FFT classification only. **No audio stored.** |
| Camera scene | `termux-camera-photo` | Brightness only. **Images deleted immediately.** |
| Location | Network location | Coarse context (home/work/away). **No GPS coords stored.** |

---

## Configuration

Edit `CONFIG` at the top of each agent file:

**laptop_agent/agent.py:**
```python
CONFIG = {
    "backend_url": "http://YOUR_LAPTOP_IP:8000",
    "telemetry_interval": 30,          # push every 30s
    "doomscroll_threshold": 120,        # 2 min before doom-scroll alert
}
```

**android_agent/agent.py:**
```python
CONFIG = {
    "backend_url": "http://YOUR_LAPTOP_IP:8000",
    "doomscroll_threshold_sec": 120,
    "telemetry_interval": 60,
}
```

---

## Adding Your Own Sites & Apps

In `laptop_agent/agent.py`:
```python
DISTRACTION_SITES = ["youtube.com", "reddit.com", ...]  # add your own
PRODUCTIVE_APPS   = ["code", "vim", "nvim", ...]        # add your own
```

In `android_agent/agent.py`:
```python
DISTRACTION_APPS = ["com.instagram.android", ...]
PRODUCTIVE_APPS  = ["com.termux", "com.notion.id", ...]
```

---

## File Structure

```
companion/
├── laptop_agent/
│   ├── agent.py          # Main laptop agent daemon
│   └── setup.sh          # Install + systemd service setup
├── android_agent/
│   ├── agent.py          # Main Android agent (Termux)
│   └── setup.sh          # Termux setup guide
├── backend/
│   ├── backend.py        # FastAPI brain + AI nudge engine
│   └── requirements.txt
└── README.md

~/.companion/             # Runtime data (auto-created)
├── laptop_agent.log
├── android_agent.log
├── laptop_state.json     # Last 1000 events (local backup)
├── android_state.json
└── brain/
    ├── telemetry.jsonl   # Full event log
    ├── insights.json     # Latest AI summary
    └── nudges.json       # Nudge history
```

---

## Next Steps

Once you have this running, the next layer to build:

1. **Behavior Baseline** — after 1 week of data, compute your personal norms (peak focus hours, average distraction, etc.)
2. **Companion Hardware** — the Pi Zero 2W device that shows nudges and runs a local model
3. **Pattern Dashboard** — web UI showing your weekly trends
4. **Smart Scheduling** — companion learns your best hours and suggests when to tackle hard tasks

---

## Troubleshooting

**xdotool not finding window on Wayland?**  
Install `xdotool` and run your session in XWayland mode, or use `hyprctl` if on Hyprland.

**Android app usage returns empty?**  
Go to Settings > Apps > Special app access > Usage access > enable Termux.

**Backend not reachable from phone?**  
Make sure both devices are on the same WiFi. Use your laptop's local IP (e.g. `192.168.1.x`), not `localhost`.

**No AI responses (no API key)?**  
Install [Ollama](https://ollama.ai) and run `ollama pull phi3` for a fully local model — no API key needed.
