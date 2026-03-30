"""Configuration loaded from environment variables with sensible defaults."""

import os
import logging
from collections import defaultdict
import asyncio
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

# --- Required (must be set in .env or environment) ---

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
ALLOWED_USER_ID = int(os.environ.get("TELEGRAM_ALLOWED_USER_ID", "0"))

# --- Paths ---

SESSIONS_FILE = os.environ.get("SESSIONS_FILE", os.path.expanduser("~/.telegram_bot_sessions.json"))
DOWNLOAD_DIR = os.environ.get("DOWNLOAD_DIR", os.path.expanduser("~/telegram_downloads"))
CLAUDE_CMD = os.environ.get("CLAUDE_CMD", "claude")

# --- Timing ---

EDIT_INTERVAL = float(os.environ.get("EDIT_INTERVAL", "0.15"))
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

# --- Global state ---

active_processes: dict[int, asyncio.subprocess.Process] = {}
active_sessions: dict[int, object] = {}
cancel_flags: dict[int, bool] = {}
user_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

# --- UI ---

STOP_BUTTON = InlineKeyboardMarkup([[InlineKeyboardButton("\u23f9 Stop", callback_data="stop")]])
