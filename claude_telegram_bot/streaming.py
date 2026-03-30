"""Core streaming handler — bridges Claude CLI events to progressive Telegram edits."""

import asyncio
import html
import json
import time

from .config import active_processes, active_sessions, cancel_flags, STOP_BUTTON, log
from .claude import StreamingClaudeSession
from .state import MessageState
from .session import update_session_stats
from .telegram_helpers import safe_edit, send_final_response


async def _flush_display(bot, state):
    """Edit the Telegram message with the current display text."""
    display = state.build_display_text()
    await safe_edit(bot, state.chat_id, state.message_id, display, reply_markup=STOP_BUTTON)
    state.last_edit_time = time.time()
    state.last_edit_text = display


async def _show_stopped(bot, state):
    """Show the 'stopped by user' message."""
    state.state = MessageState.ERROR
    text = state.build_display_text()
    stopped_text = text.replace(" \u2588", "") if text else ""
    stopped_text += "\n\n\u23f9 <i>Stopped by user</i>"
    await safe_edit(bot, state.chat_id, state.message_id, stopped_text, parse_mode="HTML")


async def process_streaming_response(bot, update, prompt, session_id, initialized=False):
    """Main streaming loop: send message, edit progressively, finalize."""
    user_id = update.effective_user.id

    msg = await update.message.reply_text("\U0001f9e0 Thinking...", reply_markup=STOP_BUTTON)
    state = MessageState(update.effective_chat.id, msg.message_id)
    state.state = MessageState.THINKING
    state.thinking_start = time.time()
    state.session_id = session_id

    session = StreamingClaudeSession(prompt, session_id, initialized=initialized)
    active_processes[user_id] = None
    active_sessions[user_id] = session
    cancel_flags[user_id] = False

    in_thinking = False
    in_tool_use = False

    try:
        async for event in session.events():
            if session.process:
                active_processes[user_id] = session.process

            # Check cancel
            if cancel_flags.get(user_id):
                await session.kill()
                await _show_stopped(bot, state)
                return state

            evt_type = event.get("type")

            # Heartbeat
            if evt_type == "_heartbeat":
                if state.build_display_text() != state.last_edit_text:
                    await _flush_display(bot, state)
                continue

            # Internal error
            if evt_type == "_error":
                state.state = MessageState.ERROR
                await safe_edit(bot, state.chat_id, state.message_id, f"\u274c {event['message']}")
                return state

            # Result event
            if evt_type == "result":
                state.session_id = event.get("session_id", session_id)
                state.cost_usd = event.get("total_cost_usd")
                if not state.text_buffer.strip():
                    result_text = event.get("result", "")
                    if result_text:
                        state.text_buffer = result_text
                continue

            # Assistant message snapshot fallback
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

            if evt_type != "stream_event":
                continue

            inner = event.get("event", {})
            inner_type = inner.get("type")

            if inner_type == "content_block_start":
                _handle_block_start(inner, state)
                in_thinking, in_tool_use = _update_block_flags(inner, in_thinking, in_tool_use)
                if in_tool_use:
                    state.last_edit_time = 0
                    if state.should_edit():
                        await _flush_display(bot, state)

            elif inner_type == "content_block_delta":
                _handle_block_delta(inner, state)
                if state.should_edit():
                    await _flush_display(bot, state)

            elif inner_type == "content_block_stop":
                in_thinking, in_tool_use = _handle_block_stop(state, in_thinking, in_tool_use)
                if not in_thinking and state.thinking_elapsed is not None:
                    await _flush_display(bot, state)

            # Tool results from user events
            if evt_type == "user":
                _handle_tool_result(event, state)
                state.last_edit_time = 0
                if state.should_edit():
                    await _flush_display(bot, state)

        # Post-loop cancel check
        log.info("Stream loop ended. cancel_flag=%s", cancel_flags.get(user_id))
        if cancel_flags.get(user_id):
            log.info("Cancel detected post-loop, showing stopped message")
            await _show_stopped(bot, state)
            return state

        # Finalization
        state.state = MessageState.DONE
        final_text = state.build_final_message()
        raw_text = state.build_display_text()
        await send_final_response(bot, state.chat_id, state.message_id, final_text, raw_text)

        result_sid = state.session_id or session_id
        update_session_stats(user_id, result_sid, state.cost_usd)
        return state

    except asyncio.CancelledError:
        await session.kill()
        state.state = MessageState.ERROR
        await safe_edit(bot, state.chat_id, state.message_id, "\u26d4 Cancelled")
        return state
    except Exception as e:
        log.exception("Error in streaming response")
        await session.kill()
        state.state = MessageState.ERROR
        await safe_edit(bot, state.chat_id, state.message_id, f"\u274c Error: {html.escape(str(e))}")
        return state
    finally:
        active_processes.pop(user_id, None)
        active_sessions.pop(user_id, None)
        cancel_flags.pop(user_id, None)


# --- Event dispatch helpers ---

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
