# Urch/config.py
import os
from pathlib import Path

from dotenv import load_dotenv

env_path = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(dotenv_path=env_path)


def get_env_var(key: str) -> str:
    value = os.environ.get(key)
    if not value:
        raise ValueError(f"Variable '{key}' not found in .env")
    return value


def get_env_int(key: str) -> int:
    val = get_env_var(key).strip()
    if not val.isdigit():
        raise ValueError(f"Variable '{key}' must be a valid integer, got '{val}'")
    return int(val)


def get_env_float(key: str, default: float) -> float:
    raw = os.environ.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


APPLICATION_ID = get_env_var("APPLICATION_ID")
BOT_TOKEN = get_env_var("BOT_TOKEN")
GROQ_API_KEY = get_env_var("GROQ_API_KEY")
POLLINATIONS_API_KEY = get_env_var("POLLINATIONS_API_KEY")
POLLINATIONS_PAID_API_KEY = os.environ.get("POLLINATIONS_PAID_API_KEY", "").strip()
GOOGLE_API_KEY = get_env_var("GOOGLE_API_KEY")

VERTEX_PROJECT_ID = os.environ.get("VERTEX_PROJECT_ID", "buoyant-sum-483511-p7").strip()
VERTEX_LOCATION = os.environ.get("VERTEX_LOCATION", "global").strip() or "global"
VERTEX_MONTHLY_CAP_USD = max(0.0, get_env_float("VERTEX_MONTHLY_CAP_USD", 5.0))

QUOTA_5H_CAP_USD = max(0.0, get_env_float("QUOTA_5H_CAP_USD", 0.10))
QUOTA_7D_CAP_USD = max(0.0, get_env_float("QUOTA_7D_CAP_USD", 0.30))
