"""Telegram command and message handlers."""

import asyncio
import html
import io
import subprocess
import time

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from .auth import authorized
from .config import (
    MAX_DOWNLOAD_SIZE, user_locks,
    active_processes, active_sessions, cancel_flags, log,
    AVAILABLE_MODELS, DEFAULT_MODEL, CLAUDE_CMD,
)
from .session import get_session, get_session_data, reset_session, set_session_model, get_session_model
from .media import download_telegram_file, build_media_prompt
from .telegram_helpers import send_long_message, remove_reply_markup
from .config import background_tasks
from .streaming import launch_streaming_task, check_undelivered_results

last_response_messages: dict[int, tuple[int, int]] = {}


@authorized
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle incoming text messages and media."""
    if not update.message:
        return

    user_id_cleanup = update.effective_user.id
    prev = last_response_messages.pop(user_id_cleanup, None)
    if prev:
        await remove_reply_markup(context.bot, prev[0], prev[1])

    msg = update.message
    text = (msg.text or msg.caption or "").strip()
    file_paths = []

    # --- Download any attached media ---
    has_media = bool(msg.photo or msg.document)
    if has_media:
        log.info("Media message received: photo=%s, document=%s", bool(msg.photo),
                 msg.document.file_name if msg.document else None)
    try:
        if msg.photo:
            photo = msg.photo[-1]
            if photo.file_size and photo.file_size > MAX_DOWNLOAD_SIZE:
                await msg.reply_text("Image too large (>20MB). Please compress and resend.")
                return
            path = await download_telegram_file(photo, extension=".jpg")
            file_paths.append((path, "image"))

        if msg.document:
            doc = msg.document
            if doc.file_size and doc.file_size > MAX_DOWNLOAD_SIZE:
                await msg.reply_text(f"File too large ({doc.file_size // (1024*1024)}MB > 20MB limit).")
                return
            path = await download_telegram_file(doc, original_name=doc.file_name)
            mime = doc.mime_type or ""
            if "pdf" in mime:
                desc = "PDF document"
            elif "image" in mime:
                desc = "image"
            elif mime.startswith("text/") or (doc.file_name and doc.file_name.endswith(
                ('.py', '.js', '.ts', '.rs', '.go', '.c', '.cpp', '.h', '.java', '.rb',
                 '.sh', '.yaml', '.yml', '.toml', '.json', '.xml', '.html', '.css',
                 '.md', '.txt', '.csv', '.log'))):
                desc = "text file"
            else:
                desc = f"file ({doc.file_name or 'unknown'})"
            file_paths.append((path, desc))

    except Exception as e:
        log.error("Failed to download media: %s", e, exc_info=True)
        await msg.reply_text(f"\u26a0\ufe0f Failed to download attached file: {html.escape(str(e))}")
        file_paths = []

    try:
        if msg.voice or msg.audio:
            voice = msg.voice or msg.audio
            from .media import download_voice_file
            path = await download_voice_file(voice)
            file_paths.append((path, "voice message"))
    except Exception as e:
        log.error("Failed to download voice: %s", e, exc_info=True)

    # --- Determine prompt ---
    if file_paths:
        prompt = build_media_prompt(text, file_paths)
    elif text:
        prompt = text
    else:
        return

    # Raw shell command escape
    if not file_paths and text.startswith("!"):
        cmd = text[1:].strip()
        if not cmd:
            return
        log.info("Shell command: %s", cmd)
        try:
            result = subprocess.run(
                cmd, shell=True, capture_output=True, text=True,
                cwd="/root"
            )
            output = (result.stdout + result.stderr).strip() or "\u2705 (no output)"
            await send_long_message(
                context.bot, update.effective_chat.id,
                f"<pre>{html.escape(output)}</pre>",
                parse_mode="HTML",
                reply_to_message_id=update.message.message_id,
            )
        except Exception as e:
            await msg.reply_text(f"\u274c {html.escape(str(e))}")
        return

    user_id = update.effective_user.id

    # Deliver any previously completed but undelivered results first
    await check_undelivered_results(context.bot, user_id)

    # Per-user lock to prevent interleaved launches
    async with user_locks[user_id]:
        # Wait for any existing background task to finish before starting a new one
        existing = background_tasks.get(user_id)
        if existing and existing.consumer_task and not existing.consumer_task.done():
            try:
                await asyncio.wait_for(existing.consumer_task, timeout=5)
            except (asyncio.TimeoutError, Exception):
                pass  # Proceed anyway — old task will clean up on its own

        session_id, initialized = get_session(user_id)
        task = await launch_streaming_task(context.bot, update, prompt, session_id, initialized)
        # Store reference for button removal on next message
        # The response_message_id will be set asynchronously by the consumer
        last_response_messages[user_id] = (update.effective_chat.id, task.status_message_id)


@authorized
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = get_session_data(update.effective_user.id)
    await update.message.reply_text(
        "\U0001f5a5 <b>Claude Code Terminal Bot</b>\n\n"
        "Send any message to talk to Claude Code.\n\n"
        "<b>Commands:</b>\n"
        "  <code>!command</code> \u2014 run a shell command directly\n"
        "  /new \u2014 start a fresh session\n"
        "  /status \u2014 session info &amp; cost\n"
        "  /help \u2014 full command reference\n"
        "  /export \u2014 export conversation\n"
        "  /cancel \u2014 cancel active request\n\n"
        f"Session: <code>{data['id'][:8]}...</code>",
        parse_mode="HTML"
    )


@authorized
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "<b>Claude Code Terminal Bot \u2014 Help</b>\n\n"
        "<b>Messaging</b>\n"
        "Send any text to chat with Claude Code. Claude has full access to "
        "tools (Bash, file read/write, grep, web search) and will use them "
        "as needed.\n\n"
        "<b>Shell Commands</b>\n"
        "Prefix with <code>!</code> to run a shell command directly:\n"
        "  <code>!ls -la /root</code>\n"
        "  <code>!docker ps</code>\n\n"
        "<b>Commands</b>\n"
        "  /new \u2014 Start a fresh Claude session (new context)\n"
        "  /status \u2014 Show session info, request count, cumulative cost\n"
        "  /export \u2014 Export the current session conversation as a file\n"
        "  /cancel \u2014 Cancel the active Claude request\n"
        "  /help \u2014 Show this message\n"
        "  /start \u2014 Show welcome message\n\n"
        "<b>During Responses</b>\n"
        "  \u23f9 <b>Stop</b> button \u2014 tap to interrupt the current response\n"
        "  \U0001f9e0 Thinking indicator \u2014 shows elapsed time\n"
        "  \u2705/\u274c Tool indicators \u2014 show what tools are being used\n"
        "  \u2588 Cursor \u2014 shows text is still streaming\n\n"
        "<b>Media</b>\n"
        "Send photos, PDFs, or other files and Claude will analyze them. "
        "Add a caption to ask a specific question about the file.\n\n"
        "<b>Tips</b>\n"
        "\u2022 Claude remembers context within a session\n"
        "\u2022 Use /new to start fresh if context gets stale\n"
        "\u2022 Long responses are automatically split or attached as files",
        parse_mode="HTML"
    )


@authorized
async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = get_session_data(update.effective_user.id)
    session_id = data.get("id", "unknown")
    created_at = data.get("created_at", 0)
    total_cost = data.get("total_cost_usd", 0.0)
    req_count = data.get("request_count", 0)
    initialized = data.get("initialized", False)

    if created_at:
        age_secs = time.time() - created_at
        if age_secs < 3600:
            age_str = f"{age_secs / 60:.0f} minutes"
        elif age_secs < 86400:
            age_str = f"{age_secs / 3600:.1f} hours"
        else:
            age_str = f"{age_secs / 86400:.1f} days"
    else:
        age_str = "unknown"

    is_active = update.effective_user.id in active_processes
    status_icon = "\U0001f7e2" if is_active else "\u26aa"

    await update.message.reply_text(
        f"<b>Session Status</b>\n\n"
        f"  {status_icon} Status: {'Active' if is_active else 'Idle'}\n"
        f"  \U0001f194 Session: <code>{session_id[:8]}...</code>\n"
        f"  \U0001f4ac Requests: {req_count}\n"
        f"  \U0001f4b0 Total cost: ${total_cost:.4f}\n"
        f"  \u23f1 Age: {age_str}\n"
        f"  \U0001f504 Initialized: {'Yes' if initialized else 'No'}",
        parse_mode="HTML"
    )


@authorized
async def cmd_export(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = get_session_data(update.effective_user.id)
    session_id = data.get("id", "")

    if not data.get("initialized"):
        await update.message.reply_text("No conversation to export yet.")
        return

    from .config import CLAUDE_CMD
    try:
        result = subprocess.run(
            [CLAUDE_CMD, "export", "--session-id", session_id],
            capture_output=True, text=True, cwd="/root"
        )
        output = result.stdout.strip()
        if not output:
            await update.message.reply_text("Session export returned empty. The session may have expired.")
            return

        bio = io.BytesIO(output.encode("utf-8"))
        bio.name = f"session_{session_id[:8]}.json"
        await context.bot.send_document(
            chat_id=update.effective_chat.id,
            document=bio,
            caption=f"\U0001f4e4 Session <code>{session_id[:8]}...</code> exported",
            parse_mode="HTML",
        )
    except subprocess.TimeoutExpired:
        await update.message.reply_text("\u23f0 Export timed out.")
    except Exception as e:
        log.warning("Export failed: %s", e)
        await update.message.reply_text(f"\u274c Export failed: {html.escape(str(e))}")


@authorized
async def cmd_model(update: Update, context: ContextTypes.DEFAULT_TYPE):
    current_model = get_session_model(update.effective_user.id) or DEFAULT_MODEL
    current_name = "Unknown"
    for name, model_id in AVAILABLE_MODELS.items():
        if model_id == current_model:
            current_name = name
            break
    buttons = []
    row = []
    for name, model_id in AVAILABLE_MODELS.items():
        marker = "\u2022 " if model_id == current_model else ""
        row.append(InlineKeyboardButton(f"{marker}{name}", callback_data=f"model:{model_id}"))
        if len(row) == 3:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    markup = InlineKeyboardMarkup(buttons)
    await update.message.reply_text(
        f"<b>Model Selection</b>\n\nCurrent: <code>{current_name}</code>",
        parse_mode="HTML", reply_markup=markup,
    )


@authorized
async def cmd_new(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = get_session_data(update.effective_user.id)
    old_cost = data.get("total_cost_usd", 0.0)
    old_requests = data.get("request_count", 0)
    new_id = reset_session(update.effective_user.id)
    summary = f"\U0001f504 New session started.\nSession: <code>{new_id[:8]}...</code>"
    if old_requests > 0:
        summary += f"\n\n<i>Previous: {old_requests} turns, ${old_cost:.4f}</i>"
    await update.message.reply_text(summary, parse_mode="HTML")


@authorized
async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cancel_flags[user_id] = True
    # Kill the Claude subprocess
    sess = active_sessions.get(user_id)
    if sess:
        await sess.kill()
    # Cancel the producer task (consumer will drain remaining events)
    bg = background_tasks.get(user_id)
    if bg and bg.producer_task and not bg.producer_task.done():
        bg.producer_task.cancel()
    if sess or bg:
        await update.message.reply_text("\u26d4 Request cancelled.")
    else:
        await update.message.reply_text("No active request to cancel.")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.from_user:
        return
    from .config import ALLOWED_USER_ID
    if query.from_user.id != ALLOWED_USER_ID:
        await query.answer("Not authorized")
        return

    data = query.data
    user_id = query.from_user.id

    if data == "stop":
        cancel_flags[user_id] = True
        sess = active_sessions.get(user_id)
        if sess:
            await sess.kill()
        bg = background_tasks.get(user_id)
        if bg and bg.producer_task and not bg.producer_task.done():
            bg.producer_task.cancel()
        await query.answer("\u23f9 Stopping...")

    elif data == "explain":
        await query.answer("Explaining...")
        await remove_reply_markup(context.bot, query.message.chat_id, query.message.message_id)
        last_response_messages.pop(user_id, None)
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="<i>\u27a1 Asking Claude to explain further...</i>",
            parse_mode="HTML",
        )

    elif data == "retry":
        await query.answer("Retrying...")
        await remove_reply_markup(context.bot, query.message.chat_id, query.message.message_id)
        last_response_messages.pop(user_id, None)
        await query.message.reply_text("<i>Please resend your message to retry.</i>", parse_mode="HTML")

    elif data == "new_session":
        new_id = reset_session(user_id)
        await remove_reply_markup(context.bot, query.message.chat_id, query.message.message_id)
        last_response_messages.pop(user_id, None)
        await query.answer(f"New session: {new_id[:8]}...")
        await query.message.reply_text(
            f"\U0001f504 New session started.\nSession: <code>{new_id[:8]}...</code>",
            parse_mode="HTML",
        )

    elif data == "export":
        await query.answer("Exporting...")
        session_data = get_session_data(user_id)
        session_id = session_data.get("id", "")
        if not session_data.get("initialized"):
            await query.message.reply_text("No conversation to export yet.")
            return
        import subprocess
        try:
            result = subprocess.run(
                [CLAUDE_CMD, "export", "--session-id", session_id],
                capture_output=True, text=True, cwd="/root"
            )
            output = result.stdout.strip()
            if output:
                bio = io.BytesIO(output.encode("utf-8"))
                bio.name = f"session_{session_id[:8]}.json"
                await context.bot.send_document(
                    chat_id=query.message.chat_id, document=bio,
                    caption=f"\U0001f4e4 Session <code>{session_id[:8]}...</code>",
                    parse_mode="HTML",
                )
            else:
                await query.message.reply_text("Export returned empty.")
        except Exception as e:
            await query.message.reply_text(f"\u274c Export failed: {html.escape(str(e))}")

    elif data.startswith("model:"):
        model_id = data[6:]
        set_session_model(user_id, model_id)
        model_name = model_id
        for name, mid in AVAILABLE_MODELS.items():
            if mid == model_id:
                model_name = name
                break
        await query.answer(f"Switched to {model_name}")
        await query.edit_message_text(
            f"<b>Model Selection</b>\n\nCurrent: <code>{model_name}</code> \u2705",
            parse_mode="HTML",
        )

    elif data.startswith("download:"):
        file_path = data[9:]
        import os
        if os.path.isfile(file_path):
            await query.answer("Sending file...")
            with open(file_path, "rb") as f:
                await context.bot.send_document(
                    chat_id=query.message.chat_id, document=f,
                    filename=os.path.basename(file_path),
                )
        else:
            await query.answer("File not found", show_alert=True)

    else:
        await query.answer()
