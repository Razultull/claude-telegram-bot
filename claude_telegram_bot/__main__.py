"""Entrypoint for the Claude Code Telegram Bot."""

import os
import subprocess
import sys

from telegram.ext import ApplicationBuilder, MessageHandler, CommandHandler, CallbackQueryHandler, filters

from .config import BOT_TOKEN, ALLOWED_USER_ID, DOWNLOAD_DIR, log
from .handlers import (
    handle_message, cmd_start, cmd_help, cmd_status,
    cmd_export, cmd_new, cmd_cancel, cmd_model, handle_callback,
)
from .cleanup import cleanup_old_sessions


def main():
    if not BOT_TOKEN:
        print("ERROR: TELEGRAM_BOT_TOKEN environment variable is not set.", file=sys.stderr)
        print("Copy .env.example to .env and fill in your values.", file=sys.stderr)
        sys.exit(1)

    if not ALLOWED_USER_ID:
        print("ERROR: TELEGRAM_ALLOWED_USER_ID environment variable is not set.", file=sys.stderr)
        sys.exit(1)

    os.makedirs(DOWNLOAD_DIR, exist_ok=True)

    # Clean up any orphaned claude processes on startup
    try:
        subprocess.run(["pkill", "-f", "claude.*--output-format.*stream-json"],
                       capture_output=True, timeout=5)
    except Exception:
        pass

    app = ApplicationBuilder().token(BOT_TOKEN).concurrent_updates(True).build()

    # Commands
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("new", cmd_new))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("export", cmd_export))
    app.add_handler(CommandHandler("model", cmd_model))

    # Callbacks & messages
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(
        (filters.TEXT | filters.PHOTO | filters.Document.ALL | filters.VOICE | filters.AUDIO) & ~filters.COMMAND,
        handle_message,
    ))

    # Session cleanup job — every hour
    app.job_queue.run_repeating(cleanup_old_sessions, interval=3600, first=60)

    log.info("Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
