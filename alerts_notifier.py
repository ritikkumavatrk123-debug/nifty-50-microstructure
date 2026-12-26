"""Telegram Monitoring Alerts (optional, env-configured, anti-spam cooldown).

Alerts when:
  - Feed silent > 60s during market hours
  - Free disk drops below 10 GB
  - Upstox Analytics Token JWT expires within 30 days

Configure in `.env`:
  TELEGRAM_BOT_TOKEN=...
  TELEGRAM_CHAT_ID=...
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import time
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"

_last_sent: dict[str, float] = {}


def load_env() -> dict[str, str]:
    out: dict[str, str] = {}
    if ENV_PATH.exists():
        for ln in ENV_PATH.read_text(encoding="utf-8").splitlines():
            if "=" in ln and not ln.strip().startswith("#"):
                k, v = ln.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def send_telegram_alert(key: str, message: str, cooldown_sec: float = 900.0) -> dict[str, str]:
    now = time.monotonic()
    if (now - _last_sent.get(key, 0.0)) < cooldown_sec:
        return {"status": "COOLDOWN_SKIPPED"}
    env = load_env()
    tok = env.get("TELEGRAM_BOT_TOKEN")
    cid = env.get("TELEGRAM_CHAT_ID")
    if not tok or not cid:
        return {"status": "NOT_CONFIGURED"}
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": f"[Kautilya Alert]\n{message}"},
            timeout=8,
        )
        if r.status_code == 200:
            _last_sent[key] = now
            return {"status": "SENT"}
        return {"status": f"HTTP_{r.status_code}"}
    except Exception as e:
        return {"status": f"ERR: {str(e)[:80]}"}


def check_jwt_expiry_days(token: str | None) -> int | None:
    """Decode JWT exp claim locally without verifying signature to warn <30d before expiry."""
    if not token or token.count(".") < 2:
        return None
    try:
        payload_b64 = token.split(".")[1]
        pad = "=" * ((4 - len(payload_b64) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + pad).decode("utf-8"))
        exp = payload.get("exp")
        if not exp:
            return None
        days_left = (dt.datetime.fromtimestamp(float(exp), tz=dt.timezone.utc) - dt.datetime.now(tz=dt.timezone.utc)).days
        return int(days_left)
    except Exception:
        return None
