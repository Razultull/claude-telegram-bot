"""Core streaming handler — bridges Claude CLI events to progressive Telegram edits.

Two-message architecture:
  1. Status message (thinking + tools) — edited in-place during streaming
  2. Response message (text only) — sent via draft when first text arrives
On completion, status collapses to a one-liner and response gets action buttons.
"""

import asyncio
import html
import json
import os
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from .config import (
    active_processes, active_sessions, cancel_flags, background_tasks,
    BackgroundTask,
    STOP_BUTTON, DONE_BUTTONS, DRAFT_INTERVAL, FILE_SIZE_LIMIT,
    MAX_DELIVERY_FAILURES, DELIVERY_RETRY_DELAYS,
    log,
)
from .claude import StreamingClaudeSession
from .state import MessageState
from .session import update_session_stats, get_session_model, get_session_data
from .telegram_helpers import (
    safe_edit, safe_draft, send_final_response,
    collapse_status_message, _safe_send,
)


# ---------------------------------------------------------------------------
# Display flush helpers
# ---------------------------------------------------------------------------

async def _flush_status(bot, state):
    """Edit the status message with current thinking + tool state (HTML)."""
    display = state.build_status_text()
    await safe_edit(bot, state.chat_id, state.message_id, display,
                    parse_mode="HTML", reply_markup=STOP_BUTTON)
    state.last_edit_time = time.time()
    state.last_edit_text = display


async def _flush_response_draft(bot, state):
    """Send a draft update for the response message."""
    text = state.build_response_text()
    if not text:
        return
    await safe_draft(bot, state.chat_id, text,
                     reply_to_message_id=state._user_message_id)
    state.last_edit_time = time.time()


async def _flush_response_edit(bot, state):
    """Fallback: edit the response message (if drafts unavailable). HTML."""
    text = state.build_response_text()
    if not text or not state.response_message_id:
        return
    await safe_edit(bot, state.chat_id, state.response_message_id, text,
                    parse_mode="HTML", reply_markup=STOP_BUTTON)
    state.last_edit_time = time.time()


async def _flush_display(bot, state):
    """Single-message flush (used when no tools are involved). HTML."""
    display = state.build_display_text()
    await safe_edit(bot, state.chat_id, state.message_id, display,
                    parse_mode="HTML", reply_markup=STOP_BUTTON)
    state.last_edit_time = time.time()
    state.last_edit_text = display


async def _show_stopped(bot, state):
    """Show the 'stopped by user' message."""
    state.state = MessageState.ERROR
    # Update status message
    stopped_text = state.build_status_text()
    stopped_text += "\n\n\u23f9 <i>Stopped by user</i>"
    await safe_edit(bot, state.chat_id, state.message_id, stopped_text, parse_mode="HTML")
    # If there's a response message, remove its stop button
    if state.response_message_id:
        await safe_edit(bot, state.chat_id, state.response_message_id,
                        state.build_response_text().replace(" \u2588", "").replace(" ...", ""),
                        parse_mode="HTML")


# ---------------------------------------------------------------------------
# Launch (entry point — returns immediately, tasks run in background)
# ---------------------------------------------------------------------------

async def launch_streaming_task(bot, update, prompt, session_id, initialized=False):
    """Set up producer/consumer tasks and return the BackgroundTask immediately.

    The producer reads Claude CLI events into a queue; the consumer delivers
    them to Telegram.  Neither task dying kills the other — Claude finishes
    its work regardless of Telegram connectivity.
    """
    user_id = update.effective_user.id
    user_message_id = update.message.message_id if update.message else None

    # Typing indicator — immediate feedback
    try:
        await bot.send_chat_action(update.effective_chat.id, "typing")
    except Exception:
        pass

    model = get_session_model(user_id)
    session_data = get_session_data(user_id)
    turn_number = session_data.get("request_count", 0) + 1

    msg = await update.message.reply_text("\U0001f9e0 Thinking...", reply_markup=STOP_BUTTON)
    state = MessageState(update.effective_chat.id, msg.message_id)
    state.state = MessageState.THINKING
    state.thinking_start = time.time()
    state.session_id = session_id
    state.original_prompt = prompt
    state.turn_number = turn_number
    state._user_message_id = user_message_id
    state._use_drafts = True
    state._has_tools = False

    session = StreamingClaudeSession(prompt, session_id, initialized=initialized, model=model)
    active_processes[user_id] = None
    active_sessions[user_id] = session
    cancel_flags[user_id] = False

    task = BackgroundTask(
        user_id=user_id,
        chat_id=update.effective_chat.id,
        status_message_id=msg.message_id,
        session=session,
        state=state,
    )
    background_tasks[user_id] = task

    # Launch producer and consumer as independent tasks
    task.producer_task = asyncio.create_task(
        _producer(task, session_id),
        name=f"producer-{user_id}",
    )
    task.consumer_task = asyncio.create_task(
        _consumer(bot, task, session_id, user_message_id),
        name=f"consumer-{user_id}",
    )

    return task


# ---------------------------------------------------------------------------
# Producer — runs Claude to completion, feeds events into queue
# ---------------------------------------------------------------------------

async def _producer(task: BackgroundTask, session_id: str):
    """Read events from Claude subprocess and put them on the queue.

    This task runs to completion regardless of consumer state.  It is only
    cancelled by an explicit user /cancel.
    """
    session = task.session
    user_id = task.user_id

    try:
        async for event in session.events():
            if session.process:
                active_processes[user_id] = session.process

            # Check cancel flag
            if cancel_flags.get(user_id):
                await session.kill()
                await task.event_buffer.put({"type": "_cancelled"})
                task.task_status = "cancelled"
                return

            await task.event_buffer.put(event)

        # Natural completion
        task.task_status = "completed"

    except asyncio.CancelledError:
        await session.kill()
        task.task_status = "cancelled"
        await task.event_buffer.put({"type": "_cancelled"})
        raise
    except Exception as e:
        log.exception("Producer error")
        task.task_status = "failed"
        await task.event_buffer.put({"type": "_producer_error", "message": str(e)})
    finally:
        # Signal end-of-stream to consumer
        await task.event_buffer.put({"type": "_done"})
        active_processes.pop(user_id, None)
        active_sessions.pop(user_id, None)


# ---------------------------------------------------------------------------
# Consumer — reads queue and delivers to Telegram
# ---------------------------------------------------------------------------

async def _consumer(bot, task: BackgroundTask, session_id: str, user_message_id: int | None):
    """Read events from the queue and deliver them to Telegram.

    On delivery failures, switches to buffering mode instead of crashing.
    When connectivity resumes, delivers a consolidated update.
    """
    state = task.state
    user_id = task.user_id

    in_thinking = False
    in_tool_use = False

    try:
        while True:
            event = await task.event_buffer.get()
            evt_type = event.get("type")

            # ---- Sentinel events ----
            if evt_type == "_done":
                break

            if evt_type == "_cancelled":
                await _show_stopped(bot, state)
                return

            if evt_type == "_producer_error":
                state.state = MessageState.ERROR
                await _safe_deliver(bot, task,
                    lambda: safe_edit(bot, state.chat_id, state.message_id,
                                      f"\u274c Error: {html.escape(event['message'])}"))
                return

            # ---- Regular event processing (same logic as before) ----

            if evt_type == "_heartbeat":
                if state.state == MessageState.THINKING:
                    try:
                        await bot.send_chat_action(state.chat_id, "typing")
                    except Exception:
                        pass
                if not task.buffering:
                    if state._has_tools:
                        if state.build_status_text() != state.last_edit_text:
                            await _safe_deliver(bot, task, lambda: _flush_status(bot, state))
                    else:
                        if state.build_display_text() != state.last_edit_text:
                            await _safe_deliver(bot, task, lambda: _flush_display(bot, state))
                continue

            if evt_type == "_error":
                state.state = MessageState.ERROR
                await _safe_deliver(bot, task,
                    lambda: safe_edit(bot, state.chat_id, state.message_id,
                                      f"\u274c {event['message']}"))
                return

            if evt_type == "result":
                state.session_id = event.get("session_id", session_id)
                state.cost_usd = event.get("total_cost_usd")
                if not state.text_buffer.strip():
                    result_text = event.get("result", "")
                    if result_text:
                        state.text_buffer = result_text
                continue

            if evt_type == "assistant":
                message = event.get("message", {})
                content = message.get("content", [])
                if isinstance(content, list) and not state.text_buffer.strip():
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "text":
                            state.text_buffer = block.get("text", "")
                sid = event.get("session_id")
                if sid:
                    state.session_id = sid
                continue

            if evt_type == "user":
                _handle_tool_result(event, state)
                state.last_edit_time = 0
                if not task.buffering:
                    if state._has_tools and state.should_edit():
                        await _safe_deliver(bot, task, lambda: _flush_status(bot, state))
                    elif not state._has_tools and state.should_edit():
                        await _safe_deliver(bot, task, lambda: _flush_display(bot, state))
                continue

            if evt_type != "stream_event":
                continue

            inner = event.get("event", {})
            inner_type = inner.get("type")

            if inner_type == "content_block_start":
                _handle_block_start(inner, state)
                in_thinking, in_tool_use = _update_block_flags(inner, in_thinking, in_tool_use)

                if in_tool_use and not state._has_tools:
                    state._has_tools = True

                if in_tool_use and not task.buffering:
                    state.last_edit_time = 0
                    if state.should_edit():
                        await _safe_deliver(bot, task, lambda: _flush_status(bot, state))

            elif inner_type == "content_block_delta":
                _handle_block_delta(inner, state)

                if not task.buffering:
                    now = time.time()
                    interval = DRAFT_INTERVAL if state._use_drafts else 0.15

                    if state.state == MessageState.STREAMING and now - state.last_edit_time >= interval:
                        if state._has_tools:
                            if not state.response_message_id:
                                resp_text = state.build_response_text()
                                if resp_text:
                                    try:
                                        resp_msg = await _safe_send(
                                            bot, state.chat_id, resp_text,
                                            parse_mode="HTML",
                                            reply_to_message_id=user_message_id,
                                        )
                                        state.response_message_id = resp_msg.message_id
                                        state.last_edit_time = now
                                        task.delivery_failures = 0
                                    except Exception:
                                        log.warning("Failed to create response message")
                                        task.delivery_failures += 1
                                        _check_buffering(task)
                            else:
                                await _safe_deliver(bot, task, lambda: _flush_response_edit(bot, state))
                        else:
                            if state.should_edit():
                                await _safe_deliver(bot, task, lambda: _flush_display(bot, state))

                    elif state.state == MessageState.THINKING and now - state.last_edit_time >= 0.15:
                        if not task.buffering:
                            if state._has_tools:
                                await _safe_deliver(bot, task, lambda: _flush_status(bot, state))
                            else:
                                await _safe_deliver(bot, task, lambda: _flush_display(bot, state))

            elif inner_type == "content_block_stop":
                in_thinking, in_tool_use = _handle_block_stop(state, in_thinking, in_tool_use)
                if not in_thinking and state.thinking_elapsed is not None:
                    if not task.buffering:
                        if state._has_tools:
                            await _safe_deliver(bot, task, lambda: _flush_status(bot, state))
                        else:
                            await _safe_deliver(bot, task, lambda: _flush_display(bot, state))

        # -------------------------------------------------------------------
        # Post-loop: finalization
        # -------------------------------------------------------------------
        if cancel_flags.get(user_id):
            await _show_stopped(bot, state)
            return

        await _finalize(bot, task, session_id)

    except asyncio.CancelledError:
        # Consumer cancelled (e.g. user /cancel) — don't kill producer
        state.state = MessageState.ERROR
        await safe_edit(bot, state.chat_id, state.message_id, "\u26d4 Cancelled")
    except Exception as e:
        log.exception("Consumer error")
        # Store result for later delivery instead of losing it
        state.state = MessageState.ERROR
        task.final_result = state.text_buffer.strip() or None
        await safe_edit(bot, state.chat_id, state.message_id,
                        f"\u274c Delivery error: {html.escape(str(e))}")
    finally:
        cancel_flags.pop(user_id, None)
        # Don't remove from background_tasks yet if there's an undelivered result
        if task.final_result and task.task_status == "completed":
            log.info("Task completed but result undelivered for user %s — scheduling retry", user_id)
            asyncio.create_task(_retry_delivery(bot, task, session_id))
        else:
            background_tasks.pop(user_id, None)


# ---------------------------------------------------------------------------
# Delivery helpers — handle Telegram failures without killing Claude
# ---------------------------------------------------------------------------

async def _safe_deliver(bot, task: BackgroundTask, coro_fn):
    """Attempt a Telegram delivery.  On failure, increment failure count
    and switch to buffering mode if threshold exceeded.
    """
    try:
        result = await coro_fn()
        # safe_edit returns True/False; other flush helpers return None
        if result is False:
            task.delivery_failures += 1
            _check_buffering(task)
        else:
            # Successful delivery — reset failure count, exit buffering
            if task.delivery_failures > 0 or task.buffering:
                log.info("Telegram connectivity restored for user %s (after %d failures)",
                         task.user_id, task.delivery_failures)
            task.delivery_failures = 0
            task.buffering = False
    except Exception as e:
        log.warning("Delivery failed for user %s: %s", task.user_id, e)
        task.delivery_failures += 1
        _check_buffering(task)


def _check_buffering(task: BackgroundTask):
    """Switch to buffering mode if too many consecutive delivery failures."""
    if task.delivery_failures >= MAX_DELIVERY_FAILURES and not task.buffering:
        log.warning("Switching to buffering mode for user %s after %d delivery failures",
                     task.user_id, task.delivery_failures)
        task.buffering = True


# ---------------------------------------------------------------------------
# Finalization — runs after producer is done and consumer drained the queue
# ---------------------------------------------------------------------------

async def _finalize(bot, task: BackgroundTask, session_id: str):
    """Build final messages, deliver them (with retry if needed)."""
    state = task.state
    state.state = MessageState.DONE

    file_buttons = _build_file_buttons(state.written_files)
    reply_markup = _merge_buttons(DONE_BUTTONS, file_buttons)

    # Store final result text regardless — used for post-hoc delivery
    if state._has_tools:
        task.final_result = state.build_final_response_only()
    else:
        task.final_result = state.build_final_message()

    delivered = False

    if state._has_tools:
        collapsed = state.build_collapsed_status()
        if collapsed:
            await collapse_status_message(bot, state.chat_id, state.message_id, collapsed)

        if state.response_message_id:
            final_text = state.build_final_response_only()
            raw_text = state.text_buffer.strip()
            ok = await send_final_response(bot, state.chat_id, state.response_message_id,
                                           final_text, raw_text, reply_markup=reply_markup)
            delivered = ok is not False
        elif state.text_buffer.strip():
            final_text = state.build_final_response_only()
            raw_text = state.text_buffer.strip()
            try:
                resp_msg = await _safe_send(bot, state.chat_id, final_text,
                                            parse_mode="HTML", reply_markup=reply_markup)
                if resp_msg:
                    state.response_message_id = resp_msg.message_id
                    delivered = True
            except Exception:
                log.warning("Failed to send final response as new message")
    else:
        final_text = state.build_final_message()
        raw_text = state.build_display_text()
        ok = await send_final_response(bot, state.chat_id, state.message_id,
                                       final_text, raw_text, reply_markup=reply_markup)
        state.response_message_id = state.message_id
        delivered = ok is not False

    result_sid = state.session_id or session_id
    update_session_stats(task.user_id, result_sid, state.cost_usd)

    if delivered:
        task.final_result = None  # Delivered successfully, no retry needed
        background_tasks.pop(task.user_id, None)
    else:
        log.warning("Final delivery failed for user %s — will retry", task.user_id)
        # Leave in background_tasks for retry


# ---------------------------------------------------------------------------
# Post-hoc delivery — retry sending results after connectivity returns
# ---------------------------------------------------------------------------

async def _retry_delivery(bot, task: BackgroundTask, session_id: str):
    """Retry delivering the final result with exponential backoff."""
    state = task.state
    user_id = task.user_id

    for i, delay in enumerate(DELIVERY_RETRY_DELAYS):
        await asyncio.sleep(delay)

        if not task.final_result:
            # Already delivered (e.g. by check_undelivered_results)
            background_tasks.pop(user_id, None)
            return

        log.info("Retry delivery attempt %d for user %s", i + 1, user_id)
        try:
            file_buttons = _build_file_buttons(state.written_files)
            reply_markup = _merge_buttons(DONE_BUTTONS, file_buttons)

            resp_msg = await _safe_send(
                bot, state.chat_id,
                f"\u2705 <b>Task completed</b> (delivered after reconnection):\n\n{task.final_result}",
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
            if resp_msg:
                log.info("Retry delivery succeeded for user %s on attempt %d", user_id, i + 1)
                task.final_result = None
                background_tasks.pop(user_id, None)
                return
        except Exception as e:
            log.warning("Retry delivery attempt %d failed for user %s: %s", i + 1, user_id, e)

    log.error("All retry delivery attempts exhausted for user %s", user_id)
    background_tasks.pop(user_id, None)


async def check_undelivered_results(bot, user_id: int):
    """Check if there's a completed task with an undelivered result for this user.

    Called from handle_message when the user sends a new message — this is our
    signal that connectivity is back.
    """
    task = background_tasks.get(user_id)
    if not task or not task.final_result:
        return

    if task.task_status not in ("completed", "failed"):
        return  # Task still running, don't interfere

    log.info("Delivering stored result for user %s on reconnection", user_id)
    try:
        state = task.state
        file_buttons = _build_file_buttons(state.written_files)
        reply_markup = _merge_buttons(DONE_BUTTONS, file_buttons)

        await _safe_send(
            bot, state.chat_id,
            f"\u2705 <b>Previous task completed</b>:\n\n{task.final_result}",
            parse_mode="HTML",
            reply_markup=reply_markup,
        )
        task.final_result = None
        background_tasks.pop(user_id, None)
    except Exception as e:
        log.warning("Failed to deliver stored result on reconnection: %s", e)


# ---------------------------------------------------------------------------
# File download button helpers
# ---------------------------------------------------------------------------

def _build_file_buttons(written_files: list[str]) -> list[list]:
    """Build inline keyboard rows for downloadable files."""
    buttons = []
    for fp in written_files:
        if not os.path.isfile(fp):
            continue
        try:
            size = os.path.getsize(fp)
        except OSError:
            continue
        if size > FILE_SIZE_LIMIT:
            continue
        name = os.path.basename(fp)
        buttons.append(InlineKeyboardButton(f"\U0001f4e5 {name}", callback_data=f"download:{fp}"))
    # Group into rows of 2
    rows = []
    for i in range(0, len(buttons), 2):
        rows.append(buttons[i:i+2])
    return rows


def _merge_buttons(done_markup: InlineKeyboardMarkup, extra_rows: list[list]) -> InlineKeyboardMarkup:
    """Merge DONE_BUTTONS with extra file download rows."""
    rows = list(done_markup.inline_keyboard)
    if extra_rows:
        rows = extra_rows + rows  # File buttons above action buttons
    return InlineKeyboardMarkup(rows)


# ---------------------------------------------------------------------------
# Event dispatch helpers
# ---------------------------------------------------------------------------

def _handle_block_start(inner: dict, state: MessageState):
    """Process a content_block_start event."""
    block = inner.get("content_block", {})
    block_type = block.get("type")

    if block_type == "thinking":
        state.state = MessageState.THINKING
        state.thinking_start = time.time()

    elif block_type == "text":
        state.state = MessageState.STREAMING

    elif block_type == "tool_use":
        state.state = MessageState.TOOL_USE
        state._current_tool_input = ""
        state.tool_events.append({
            "name": block.get("name", "unknown"),
            "input_json": {},
            "status": "running",
            "start_time": time.time(),
            "duration": 0,
            "output_lines": 0,
            "is_error": False,
        })


def _update_block_flags(inner: dict, in_thinking: bool, in_tool_use: bool) -> tuple[bool, bool]:
    """Update thinking/tool_use flags based on block start."""
    block_type = inner.get("content_block", {}).get("type")
    if block_type == "thinking":
        return True, False
    elif block_type == "text":
        return False, False
    elif block_type == "tool_use":
        return False, True
    return in_thinking, in_tool_use


def _handle_block_delta(inner: dict, state: MessageState):
    """Process a content_block_delta event."""
    delta = inner.get("delta", {})
    delta_type = delta.get("type")

    if delta_type == "text_delta":
        was_empty = not state.text_buffer.strip()
        state.text_buffer += delta.get("text", "")
        state.state = MessageState.STREAMING
        if was_empty:
            state.last_edit_time = 0

    elif delta_type == "thinking_delta":
        # Capture thinking content
        state.thinking_text += delta.get("thinking", "")

    elif delta_type == "input_json_delta":
        state._current_tool_input += delta.get("partial_json", "")


def _handle_block_stop(state: MessageState, in_thinking: bool, in_tool_use: bool) -> tuple[bool, bool]:
    """Process a content_block_stop event. Returns updated (in_thinking, in_tool_use)."""
    if in_thinking:
        if state.thinking_start:
            state.thinking_elapsed = round(time.time() - state.thinking_start, 1)
        state.state = MessageState.STREAMING
        return False, in_tool_use

    if in_tool_use and state.tool_events:
        tool = state.tool_events[-1]
        try:
            tool["input_json"] = json.loads(state._current_tool_input) if state._current_tool_input else {}
        except json.JSONDecodeError:
            tool["input_json"] = {}
        # Track written files for download buttons
        tool_name = tool.get("name", "")
        if tool_name in ("Write", "Edit") and isinstance(tool["input_json"], dict):
            file_path = tool["input_json"].get("file_path", "")
            if file_path and file_path not in state.written_files:
                state.written_files.append(file_path)
        state._current_tool_input = ""
        return in_thinking, False

    return in_thinking, in_tool_use


def _handle_tool_result(event: dict, state: MessageState):
    """Process a tool result from a user event."""
    message = event.get("message", {})
    content = message.get("content", [])
    for block in content if isinstance(content, list) else []:
        if isinstance(block, dict) and block.get("type") == "tool_result":
            if state.tool_events:
                tool = state.tool_events[-1]
                tool["status"] = "error" if block.get("is_error") else "done"
                tool["duration"] = round(time.time() - tool.get("start_time", time.time()), 1)
                result_content = block.get("content", "")
                if isinstance(result_content, str):
                    tool["output_lines"] = len(result_content.strip().split("\n")) if result_content.strip() else 0
                elif isinstance(result_content, list):
                    text_parts = [b.get("text", "") for b in result_content if isinstance(b, dict)]
                    full_text = "\n".join(text_parts)
                    tool["output_lines"] = len(full_text.strip().split("\n")) if full_text.strip() else 0
                tool["is_error"] = block.get("is_error", False)
