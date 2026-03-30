"""Periodic cleanup of old sessions and downloaded files."""

import os
import time

from telegram.ext import ContextTypes

from .config import DOWNLOAD_DIR, SESSION_MAX_AGE, DOWNLOAD_MAX_AGE, log
from .session import load_sessions, save_sessions


async def cleanup_old_sessions(context: ContextTypes.DEFAULT_TYPE):
    """Remove sessions older than SESSION_MAX_AGE and downloads older than DOWNLOAD_MAX_AGE."""
    sessions = load_sessions()
    now = time.time()
    to_remove = []

    for key, data in sessions.items():
        if isinstance(data, dict):
            created = data.get("created_at", 0)
            if created and now - created > SESSION_MAX_AGE:
                to_remove.append(key)
        elif isinstance(data, str):
            to_remove.append(key)

    if to_remove:
        for key in to_remove:
            del sessions[key]
        save_sessions(sessions)
        log.info("Cleaned up %d old sessions", len(to_remove))

    # Clean up old downloads
    if os.path.exists(DOWNLOAD_DIR):
        cleaned = 0
        for fname in os.listdir(DOWNLOAD_DIR):
            fpath = os.path.join(DOWNLOAD_DIR, fname)
            try:
                if os.path.isfile(fpath) and now - os.path.getmtime(fpath) > DOWNLOAD_MAX_AGE:
                    os.remove(fpath)
                    cleaned += 1
            except OSError:
                pass
        if cleaned:
            log.info("Cleaned up %d old downloads", cleaned)
