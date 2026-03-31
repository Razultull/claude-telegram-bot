"""Session persistence — load/save/get/reset sessions from a JSON file."""

import json
import os
import time
import uuid

from .config import SESSIONS_FILE, log


def load_sessions() -> dict:
    if os.path.exists(SESSIONS_FILE):
        try:
            with open(SESSIONS_FILE, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            log.warning("Corrupt sessions file, starting fresh")
            return {}
    return {}


def save_sessions(sessions: dict) -> None:
    tmp = SESSIONS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(sessions, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, SESSIONS_FILE)


def _default_session() -> dict:
    return {
        "id": str(uuid.uuid4()),
        "initialized": False,
        "created_at": time.time(),
        "total_cost_usd": 0.0,
        "request_count": 0,
        "model": "",
    }


def _ensure_session(sessions: dict, key: str) -> dict:
    """Ensure key exists in sessions dict and is in the current format. Returns the session dict."""
    if key not in sessions:
        sessions[key] = _default_session()
    elif isinstance(sessions[key], str):
        # Handle legacy format (plain string session ID)
        s = _default_session()
        s["id"] = sessions[key]
        sessions[key] = s
    return sessions[key]


def get_session(user_id: int) -> tuple[str, bool]:
    """Returns (session_id, is_initialized) tuple."""
    sessions = load_sessions()
    data = _ensure_session(sessions, str(user_id))
    save_sessions(sessions)
    return data["id"], data.get("initialized", False)


def get_session_data(user_id: int) -> dict:
    """Returns full session dict."""
    sessions = load_sessions()
    data = _ensure_session(sessions, str(user_id))
    save_sessions(sessions)
    return data


def update_session_stats(user_id: int, session_id: str, cost_usd: float = 0.0) -> None:
    """Update session with new stats after a successful exchange."""
    sessions = load_sessions()
    _ensure_session(sessions, str(user_id))
    data = sessions[str(user_id)]
    data["id"] = session_id
    data["initialized"] = True
    data["total_cost_usd"] = data.get("total_cost_usd", 0.0) + (cost_usd or 0.0)
    data["request_count"] = data.get("request_count", 0) + 1
    save_sessions(sessions)


def reset_session(user_id: int) -> str:
    sessions = load_sessions()
    sessions[str(user_id)] = _default_session()
    save_sessions(sessions)
    return sessions[str(user_id)]["id"]


def set_session_model(user_id: int, model: str):
    """Set the model for a user's session."""
    data = load_sessions()
    key = str(user_id)
    if key in data:
        data[key]["model"] = model
        save_sessions(data)


def get_session_model(user_id: int) -> str:
    """Get the model for a user's session."""
    data = load_sessions()
    key = str(user_id)
    return data.get(key, {}).get("model", "")
