"""Configuration loaded from environment variables with sensible defaults."""

from __future__ import annotations

import asyncio
import os
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

if TYPE_CHECKING:
    from .claude import StreamingClaudeSession
    from .state import MessageState

# --- Required (must be set in .env or environment) ---

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
ALLOWED_USER_ID = int(os.environ.get("TELEGRAM_ALLOWED_USER_ID", "0"))

# --- Paths ---

SESSIONS_FILE = os.environ.get("SESSIONS_FILE", os.path.expanduser("~/.telegram_bot_sessions.json"))
DOWNLOAD_DIR = os.environ.get("DOWNLOAD_DIR", os.path.expanduser("~/telegram_downloads"))
CLAUDE_CMD = os.environ.get("CLAUDE_CMD", "claude")

# --- Timing ---

EDIT_INTERVAL = float(os.environ.get("EDIT_INTERVAL", "0.15"))
DRAFT_INTERVAL = float(os.environ.get("DRAFT_INTERVAL", "0.1"))
THINKING_UPDATE_INTERVAL = 2
HEARTBEAT_INTERVAL = 12
OVERALL_TIMEOUT = os.environ.get("OVERALL_TIMEOUT") or None
if OVERALL_TIMEOUT:
    OVERALL_TIMEOUT = float(OVERALL_TIMEOUT)

# --- Limits ---

MAX_DOWNLOAD_SIZE = 20 * 1024 * 1024  # 20MB Telegram bot API limit
TELEGRAM_MSG_LIMIT = 4096
TELEGRAM_MSG_SAFE = 4000
MAX_DISPLAY_LEN = 3500
COMMAND_TRUNCATE_LEN = 80
SHELL_TIMEOUT = None  # No timeout
SESSION_MAX_AGE = 7 * 86400       # 7 days
DOWNLOAD_MAX_AGE = 24 * 3600      # 24 hours
MAX_RETRY_ATTEMPTS = 3
MAX_DELIVERY_FAILURES = 5          # Switch to buffering mode after this many
DELIVERY_RETRY_DELAYS = [30, 60, 120, 300]  # Seconds between post-hoc retry attempts
THINKING_CONTENT_MAX = 400
FILE_SIZE_LIMIT = 50 * 1024 * 1024  # 50MB

# --- Logging ---

LOG_FILE = os.environ.get("LOG_FILE", os.path.expanduser("~/telegram_bot.log"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("tgbot")

# --- Background task dataclass ---

@dataclass
class BackgroundTask:
    """Tracks a decoupled producer/consumer streaming task."""

    user_id: int
    chat_id: int
    status_message_id: int
    session: StreamingClaudeSession
    state: MessageState
    event_buffer: asyncio.Queue = field(default_factory=asyncio.Queue)
    task_status: str = "running"        # running | completed | failed | cancelled
    final_result: str | None = None     # stored final text for post-hoc delivery
    producer_task: asyncio.Task | None = None
    consumer_task: asyncio.Task | None = None
    delivery_failures: int = 0          # consecutive Telegram delivery failures
    buffering: bool = False             # True when in buffering mode (skip edits)

# --- Global state ---

active_processes: dict[int, asyncio.subprocess.Process] = {}
active_sessions: dict[int, object] = {}
cancel_flags: dict[int, bool] = {}
user_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
background_tasks: dict[int, BackgroundTask] = {}  # user_id -> BackgroundTask

# --- UI ---

STOP_BUTTON = InlineKeyboardMarkup([[InlineKeyboardButton("\u23f9 Stop", callback_data="stop")]])
DONE_BUTTONS = InlineKeyboardMarkup([
    [InlineKeyboardButton("Explain more", callback_data="explain"),
     InlineKeyboardButton("Retry", callback_data="retry")],
    [InlineKeyboardButton("New session", callback_data="new_session"),
     InlineKeyboardButton("Export", callback_data="export")],
])

# --- Models ---

AVAILABLE_MODELS = {
    "Opus": "claude-opus-4-20250514",
    "Sonnet": "claude-sonnet-4-20250514",
    "Haiku": "claude-haiku-4-5-20251001",
}
DEFAULT_MODEL = "claude-sonnet-4-20250514"
