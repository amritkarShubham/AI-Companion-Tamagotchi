#!/usr/bin/env python3
"""
Companion Brain - Backend Server
Receives telemetry from laptop and Android agents,
runs AI analysis, generates nudges and daily insights.

Run: uvicorn backend:app --host 0.0.0.0 --port 8000 --reload
"""

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Any
from datetime import datetime, timedelta
from pathlib import Path
import json
import time
import os
import asyncio
import logging

log = logging.getLogger("companion_brain")
logging.basicConfig(level=logging.INFO)

app = FastAPI(title="Companion Brain API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Storage ────────────────────────────────────
DATA_DIR = Path.home() / ".companion" / "brain"
DATA_DIR.mkdir(parents=True, exist_ok=True)
TELEMETRY_FILE = DATA_DIR / "telemetry.jsonl"
INSIGHTS_FILE = DATA_DIR / "insights.json"
NUDGES_FILE = DATA_DIR / "nudges.json"

# In-memory state
state = {
    "laptop": {},
    "android": {},
    "last_nudge_time": 0,
    "daily_summary": {},
    "behavior_baseline": {}
}


# ── Models ─────────────────────────────────────

class TelemetryBatch(BaseModel):
    events: list[dict[str, Any]]


class NudgeRequest(BaseModel):
    device_id: str
    message: str
    urgency: str = "low"  # low / medium / high


# ── Routes ─────────────────────────────────────

@app.get("/")
def root():
    return {"status": "Companion Brain is running 🧠", "time": datetime.now().isoformat()}


@app.post("/telemetry")
async def receive_telemetry(batch: TelemetryBatch):
    """Receive telemetry from laptop and Android agents."""
    now = datetime.now().isoformat()

    for event in batch.events:
        device = event.get("device_id", "unknown")
        event_type = event.get("type", "unknown")

        # Update in-memory state
        if event_type == "telemetry":
            state[device] = event
        elif event_type == "alert":
            log.warning(f"⚠️  Alert from {device}: {event.get('subtype')} - {event.get('site') or event.get('app')}")
            await handle_alert(event)

        # Persist to JSONL log
        with open(TELEMETRY_FILE, "a") as f:
            f.write(json.dumps({**event, "received_at": now}) + "\n")

    # Trigger AI analysis periodically
    asyncio.create_task(maybe_run_analysis())

    return {"status": "ok", "received": len(batch.events)}


@app.get("/state")
def get_state():
    return {
        "laptop": state.get("laptop", {}),
        "android": state.get("android", {}),
        "last_nudge": state.get("last_nudge_time"),
    }


@app.get("/daily-summary")
async def get_daily_summary():
    """Generate and return today's behavioral summary."""
    summary = await build_daily_summary()
    return summary


@app.get("/insights")
def get_insights():
    try:
        if INSIGHTS_FILE.exists():
            return json.loads(INSIGHTS_FILE.read_text())
    except Exception:
        pass
    return {"insights": [], "generated_at": None}


@app.get("/nudges")
def get_nudges(limit: int = 20):
    try:
        if NUDGES_FILE.exists():
            nudges = json.loads(NUDGES_FILE.read_text())
            return {"nudges": nudges[-limit:]}
    except Exception:
        pass
    return {"nudges": []}


@app.post("/ask")
async def ask_companion(body: dict):
    """
    Ask the companion a direct question.
    Includes current behavioral context in the prompt.
    """
    question = body.get("question", "")
    if not question:
        raise HTTPException(400, "No question provided")

    context = build_context_summary()
    response = await call_ai(
        system=COMPANION_SYSTEM_PROMPT,
        messages=[
            {"role": "user", "content": f"Context about my day so far:\n{context}\n\nMy question: {question}"}
        ]
    )
    return {"response": response, "context_used": context[:200] + "..."}


# ── AI Integration ─────────────────────────────

COMPANION_SYSTEM_PROMPT = """You are a personal AI life companion — warm, direct, and insightful. 
You observe the user's digital behavior and help them build better habits and live more intentionally.

Your personality:
- Encouraging but honest — you notice patterns and name them clearly
- Never preachy or repetitive — say it once, then move on  
- Curious about what the user is trying to accomplish
- Brief by default — nudges are 1-2 sentences max
- Use the person's actual data when giving advice

You have access to their real-time activity on laptop and phone.
When they're doom-scrolling, name it. When they're focused, celebrate it.
Help them notice patterns they might not see themselves."""


async def call_ai(system: str, messages: list, max_tokens: int = 500) -> str:
    """Call the AI API. Supports Claude (default) or OpenAI."""
    api_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_API_KEY")
    if api_key:
        return await call_claude(system, messages, max_tokens, api_key)

    openai_key = os.environ.get("OPENAI_API_KEY")
    if openai_key:
        return await call_openai(system, messages, max_tokens, openai_key)

    # Local model fallback (Ollama)
    return await call_ollama(system, messages, max_tokens)


async def call_claude(system: str, messages: list, max_tokens: int, api_key: str) -> str:
    import aiohttp
    async with aiohttp.ClientSession() as session:
        async with session.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json"
            },
            json={
                "model": "claude-haiku-4-5-20251001",
                "max_tokens": max_tokens,
                "system": system,
                "messages": messages
            },
            timeout=aiohttp.ClientTimeout(total=30)
        ) as resp:
            data = await resp.json()
            return data["content"][0]["text"]


async def call_openai(system: str, messages: list, max_tokens: int, api_key: str) -> str:
    import aiohttp
    all_messages = [{"role": "system", "content": system}] + messages
    async with aiohttp.ClientSession() as session:
        async with session.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": "gpt-4o-mini", "messages": all_messages, "max_tokens": max_tokens}
        ) as resp:
            data = await resp.json()
            return data["choices"][0]["message"]["content"]


async def call_ollama(system: str, messages: list, max_tokens: int) -> str:
    """Fallback: local Ollama model (phi3, llama3, etc.)"""
    import aiohttp
    prompt = f"{system}\n\n" + "\n".join(
        f"{m['role'].upper()}: {m['content']}" for m in messages
    )
    async with aiohttp.ClientSession() as session:
        async with session.post(
            "http://localhost:11434/api/generate",
            json={"model": "phi3", "prompt": prompt, "stream": False}
        ) as resp:
            data = await resp.json()
            return data.get("response", "I couldn't generate a response right now.")


# ── Behavior Analysis ──────────────────────────

def build_context_summary() -> str:
    """Build a concise text summary of current state for AI prompts."""
    lines = []
    now = datetime.now()
    lines.append(f"Current time: {now.strftime('%A %I:%M %p')}")

    laptop = state.get("laptop", {})
    if laptop:
        app_summary = laptop.get("app_summary", {})
        doom = laptop.get("doom_summary", {})
        active = laptop.get("active_window", {})
        audio = laptop.get("audio", {})

        lines.append(f"Laptop: Currently in '{active.get('process', 'unknown')}' — '{active.get('title', '')[:50]}'")
        lines.append(f"Focus score today: {app_summary.get('focus_score', '?')}%")
        lines.append(f"Productive time: {app_summary.get('productive_minutes', '?')} min")
        lines.append(f"Distraction time: {doom.get('total_distraction_minutes', '?')} min")

        audio_info = audio.get("audio", {})
        if audio_info.get("is_playing_audio"):
            lines.append(f"Audio: Playing via {audio_info.get('apps_playing', [])}")
        mic = audio.get("mic", {})
        if mic.get("mic_active"):
            lines.append("Currently in a call or recording")

    android = state.get("android", {})
    if android:
        usage = android.get("usage_summary", {})
        current = android.get("current_app", {})
        doom = android.get("doom_summary", {})
        audio = android.get("audio", {})
        loc = android.get("location", {})

        lines.append(f"Phone: Currently using '{current.get('app_name', 'unknown')}'")
        lines.append(f"Phone screen time today: {usage.get('total_screen_minutes', '?')} min")
        lines.append(f"Phone distraction apps: {doom.get('total_distraction_minutes', '?')} min")
        lines.append(f"Location context: {loc.get('context', 'unknown')}")
        if audio.get("classification"):
            lines.append(f"Ambient sound: {audio.get('classification')}")

    return "\n".join(lines)


async def handle_alert(event: dict):
    """Generate an AI nudge response to a behavioral alert."""
    now = time.time()
    # Rate limit nudges to at most 1 per 10 minutes
    if now - state["last_nudge_time"] < 600:
        return
    state["last_nudge_time"] = now

    context = build_context_summary()
    subtype = event.get("subtype", "")
    site = event.get("site") or event.get("app", "")
    minutes = event.get("session_minutes") or event.get("current_session_minutes", 0)

    prompt = f"""The user has been on {site} for {minutes} minutes.

Their current context:
{context}

Generate a single, brief (1-2 sentence) nudge. Be warm but direct. 
Don't be preachy. Suggest ONE specific action they could take instead.
Do not start with "I notice" or "It looks like"."""

    try:
        nudge = await call_ai(
            system=COMPANION_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=100
        )
        log.info(f"💬 Nudge generated: {nudge}")
        save_nudge({"text": nudge, "trigger": subtype, "site": site, "timestamp": datetime.now().isoformat()})
    except Exception as e:
        log.error(f"Nudge generation failed: {e}")


async def build_daily_summary() -> dict:
    """Build an AI-generated daily behavioral summary."""
    context = build_context_summary()
    now = datetime.now()

    prompt = f"""Based on this user's activity data, write a brief daily summary:

{context}

Include:
1. What kind of day it's been (focused / scattered / mixed)
2. One specific pattern you noticed
3. One actionable suggestion for the rest of the day

Keep it to 3-4 sentences total. Be specific, not generic."""

    try:
        summary_text = await call_ai(
            system=COMPANION_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=200
        )
    except Exception as e:
        summary_text = f"Summary unavailable: {e}"

    summary = {
        "generated_at": now.isoformat(),
        "summary": summary_text,
        "raw_context": context,
    }

    INSIGHTS_FILE.write_text(json.dumps(summary, indent=2))
    return summary


def save_nudge(nudge: dict):
    nudges = []
    try:
        if NUDGES_FILE.exists():
            nudges = json.loads(NUDGES_FILE.read_text())
    except Exception:
        pass
    nudges.append(nudge)
    nudges = nudges[-100:]  # keep last 100
    NUDGES_FILE.write_text(json.dumps(nudges, indent=2))


_last_analysis = 0

async def maybe_run_analysis():
    """Run AI analysis every 5 minutes."""
    global _last_analysis
    now = time.time()
    if now - _last_analysis < 300:
        return
    _last_analysis = now
    try:
        await build_daily_summary()
    except Exception as e:
        log.error(f"Analysis error: {e}")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend:app", host="0.0.0.0", port=8000, reload=True)
