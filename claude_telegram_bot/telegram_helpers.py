"""Telegram API helpers — safe message editing, sending, and splitting."""

import asyncio
import io

from telegram.error import BadRequest, RetryAfter, TimedOut, NetworkError

from .config import TELEGRAM_MSG_LIMIT, TELEGRAM_MSG_SAFE, MAX_RETRY_ATTEMPTS, log
from .formatting import split_message_smart


async def safe_edit(bot, chat_id, message_id, text, parse_mode=None, reply_markup=None):
    """Edit a message with error handling, HTML fallback, and bounded retries."""
    if not text or not text.strip():
        text = "..."
    if len(text) > TELEGRAM_MSG_LIMIT:
        text = text[:TELEGRAM_MSG_LIMIT - 3] + "..."

    for attempt in range(MAX_RETRY_ATTEMPTS):
        try:
            await bot.edit_message_text(
                text=text,
                chat_id=chat_id,
                message_id=message_id,
                parse_mode=parse_mode,
                reply_markup=reply_markup,
            )
            return True
        except BadRequest as e:
            err = str(e).lower()
            if "message is not modified" in err:
                return True
            if "can't parse entities" in err and parse_mode:
                try:
                    await bot.edit_message_text(
                        text=text,
                        chat_id=chat_id,
                        message_id=message_id,
                        reply_markup=reply_markup,
                    )
                    return True
                except Exception:
                    return False
            log.warning("edit_message_text BadRequest: %s", e)
            return False
        except RetryAfter as e:
            log.warning("Rate limited, sleeping %s seconds (attempt %d)", e.retry_after, attempt + 1)
            await asyncio.sleep(e.retry_after)
            continue
        except (TimedOut, NetworkError) as e:
            delay = 1.5 * (attempt + 1)
            log.warning("Network issue on edit (attempt %d/%d, retry in %.1fs): %s",
                        attempt + 1, MAX_RETRY_ATTEMPTS, delay, e)
            await asyncio.sleep(delay)
            continue
        except Exception as e:
            log.warning("Unexpected edit error: %s", e)
            return False

    return False


async def safe_draft(bot, chat_id, text, reply_to_message_id=None):
    """Send a message draft for native streaming animation."""
    if not text or not text.strip():
        text = "..."
    if len(text) > TELEGRAM_MSG_LIMIT:
        text = text[:TELEGRAM_MSG_LIMIT - 3] + "..."
    try:
        await bot.send_message_draft(
            chat_id=chat_id,
            text=text,
            reply_to_message_id=reply_to_message_id,
        )
        return True
    except Exception as e:
        log.warning("send_message_draft failed: %s", e)
        return False


async def _safe_send(bot, chat_id, text, parse_mode="HTML", reply_to_message_id=None, reply_markup=None):
    """Send a single message with HTML fallback."""
    try:
        return await bot.send_message(
            chat_id=chat_id, text=text,
            parse_mode=parse_mode,
            reply_to_message_id=reply_to_message_id,
            reply_markup=reply_markup,
        )
    except BadRequest as e:
        if "can't parse entities" in str(e).lower() and parse_mode:
            return await bot.send_message(
                chat_id=chat_id, text=text,
                reply_to_message_id=reply_to_message_id,
                reply_markup=reply_markup,
            )
        raise


async def send_long_message(bot, chat_id, text, parse_mode="HTML", reply_to_message_id=None):
    """Send a message using smart splitting if needed."""
    if len(text) <= TELEGRAM_MSG_SAFE:
        return await _safe_send(bot, chat_id, text, parse_mode, reply_to_message_id)

    chunks = split_message_smart(text)
    msgs = []
    for chunk in chunks:
        msg = await _safe_send(bot, chat_id, chunk, parse_mode,
                               reply_to_message_id if not msgs else None)
        msgs.append(msg)
    return msgs[-1] if msgs else None


async def send_final_response(bot, chat_id, message_id, formatted_text, raw_text, reply_markup=None):
    """Send the final response, handling long outputs with file attachment."""
    text_len = len(formatted_text)

    if text_len <= TELEGRAM_MSG_SAFE:
        success = await safe_edit(bot, chat_id, message_id, formatted_text, parse_mode="HTML", reply_markup=reply_markup)
        if not success:
            await safe_edit(bot, chat_id, message_id, raw_text, reply_markup=reply_markup)
        return

    if text_len <= 16000:
        chunks = split_message_smart(formatted_text)
        await safe_edit(bot, chat_id, message_id, chunks[0], parse_mode="HTML")
        for i, chunk in enumerate(chunks[1:]):
            is_last = (i == len(chunks) - 2)
            await _safe_send(bot, chat_id, chunk, parse_mode="HTML",
                             reply_markup=reply_markup if is_last else None)
        return

    # Very long: edit original with summary, attach full text as file
    summary_parts = split_message_smart(formatted_text, max_len=3800)
    summary = summary_parts[0] + "\n\n<i>\u2702 Response too long \u2014 full text attached as file</i>"
    await safe_edit(bot, chat_id, message_id, summary, parse_mode="HTML")

    bio = io.BytesIO(raw_text.encode("utf-8"))
    bio.name = "response.txt"
    try:
        await bot.send_document(chat_id=chat_id, document=bio)
    except Exception as e:
        log.warning("Failed to send document: %s", e)


async def collapse_status_message(bot, chat_id, message_id, collapsed_text):
    """Collapse the status message to a compact summary, removing buttons."""
    return await safe_edit(bot, chat_id, message_id, collapsed_text, parse_mode="HTML", reply_markup=None)


async def remove_reply_markup(bot, chat_id, message_id):
    """Remove inline keyboard from a message."""
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id,
            message_id=message_id,
            reply_markup=None,
        )
        return True
    except Exception as e:
        log.debug("Failed to remove reply markup: %s", e)
        return False
