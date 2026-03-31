"""MessageState — tracks the lifecycle of a single response with visual display."""

import html
import json
import time

from .config import EDIT_INTERVAL, MAX_DISPLAY_LEN, COMMAND_TRUNCATE_LEN, THINKING_CONTENT_MAX
from .formatting import convert_markdown_to_html


class MessageState:
    """Tracks the lifecycle of a single response with visual display."""

    THINKING = "THINKING"
    STREAMING = "STREAMING"
    TOOL_USE = "TOOL_USE"
    DONE = "DONE"
    ERROR = "ERROR"

    def __init__(self, chat_id: int, message_id: int):
        self.chat_id = chat_id
        self.message_id = message_id
        self.state = None

        # Thinking
        self.thinking_start = None
        self.thinking_elapsed = None

        # Tools
        self.tool_events: list[dict] = []
        self._current_tool_input = ""

        # Text
        self.text_buffer = ""

        # Result
        self.session_id = None
        self.cost_usd = None

        # Extended tracking
        self.thinking_text = ""
        self.written_files: list[str] = []
        self.turn_number: int = 0
        self.response_message_id: int | None = None
        self.cursor_tick: int = 0
        self.original_prompt: str = ""

        # Edit throttle
        self.last_edit_time = 0
        self.last_edit_text = ""

    def _tool_input_summary(self, name: str, input_json) -> str:
        """Human-readable summary of tool input."""
        if not input_json:
            return ""
        if isinstance(input_json, str):
            try:
                input_json = json.loads(input_json)
            except (json.JSONDecodeError, TypeError):
                return ""

        if name == "Bash":
            cmd = input_json.get("command", "")
            if len(cmd) > COMMAND_TRUNCATE_LEN:
                cmd = cmd[:COMMAND_TRUNCATE_LEN - 3] + "..."
            return f"$ {cmd}" if cmd else ""
        elif name == "Read":
            fp = input_json.get("file_path", "")
            offset = input_json.get("offset")
            limit = input_json.get("limit")
            s = fp
            if offset and limit:
                s += f" ({offset}-{offset + limit})"
            return s
        elif name in ("Edit", "Write"):
            return input_json.get("file_path", "")
        elif name == "Grep":
            pattern = input_json.get("pattern", "")
            path = input_json.get("path", "")
            return f"/{pattern}/ in {path}" if path else f"/{pattern}/"
        elif name == "Glob":
            return input_json.get("pattern", "")
        elif name in ("WebSearch", "WebFetch"):
            return input_json.get("query", input_json.get("url", ""))
        else:
            for v in input_json.values():
                if isinstance(v, str) and v:
                    return v[:COMMAND_TRUNCATE_LEN]
            return ""

    def _format_tool_lane(self, tool: dict) -> str:
        """Format a single tool event for display as HTML."""
        name = tool["name"]
        status = tool.get("status", "running")
        input_json = tool.get("input_json", {})
        summary = self._tool_input_summary(name, input_json)

        if status == "running":
            icon = "\u23f3"
            lines = [f"{icon} <b>{html.escape(name)}</b>"]
            if summary:
                lines.append(f"   <code>{html.escape(summary)}</code>")
            elapsed = time.time() - tool.get("start_time", time.time())
            lines.append(f"   <i>Running... ({elapsed:.0f}s)</i>")
        elif status == "done":
            icon = "\u2705"
            duration = tool.get("duration", 0)
            output_lines = tool.get("output_lines", 0)
            lines = [f"{icon} <b>{html.escape(name)}</b>"]
            if summary:
                lines.append(f"   <code>{html.escape(summary)}</code>")
            detail = f"   Done ({duration:.1f}s)"
            if output_lines:
                detail += f" \u00b7 {output_lines} lines"
            lines.append(detail)
        elif status == "error":
            icon = "\u274c"
            lines = [f"{icon} <b>{html.escape(name)}</b>"]
            if summary:
                lines.append(f"   <code>{html.escape(summary)}</code>")
            lines.append("   Error")
        else:
            lines = [f"  <b>{html.escape(name)}</b>"]

        return "\n".join(lines)

    def build_status_text(self) -> str:
        """Shows ONLY thinking + tool lanes (for the status message). Returns HTML."""
        parts = []
        if self.state == self.THINKING and self.thinking_start:
            elapsed = time.time() - self.thinking_start
            parts.append(f"\U0001f9e0 <i>Thinking... ({elapsed:.0f}s)</i>")
        elif self.thinking_elapsed is not None:
            parts.append(f"\U0001f9e0 <i>Thought for {self.thinking_elapsed:.1f}s</i>")
        for tool in self.tool_events:
            parts.append(self._format_tool_lane(tool))
        # Tool progress counter
        done_count = sum(1 for t in self.tool_events if t.get("status") in ("done", "error"))
        total = len(self.tool_events)
        if total > 0:
            running = total - done_count
            if running > 0:
                parts.append(f"\u2699 {done_count}/{total} tools completed")
            elif done_count > 1:
                total_dur = sum(t.get("duration", 0) for t in self.tool_events)
                parts.append(f"\u2699 {done_count} tools ({total_dur:.1f}s)")
        if not parts:
            return "\U0001f9e0 <i>Thinking...</i>"
        return "\n\n".join(parts)

    def build_response_text(self) -> str:
        """Shows ONLY response text with cursor. Returns HTML."""
        text = self.text_buffer.strip()
        if not text:
            return ""
        if len(text) > MAX_DISPLAY_LEN:
            text = "...\n" + text[-MAX_DISPLAY_LEN:]
        text = convert_markdown_to_html(text)
        if self.state == self.STREAMING:
            cursor = "\u2588" if self.cursor_tick % 2 == 0 else " "
            self.cursor_tick += 1
            text += f" {cursor}"
        elif self.state == self.TOOL_USE:
            text += " ..."
        return text

    def build_collapsed_status(self) -> str:
        """Compact one-liner for completed status."""
        parts = []
        if self.thinking_elapsed is not None:
            parts.append(f"\U0001f9e0 {self.thinking_elapsed:.1f}s")
        if self.tool_events:
            from collections import Counter
            counts = Counter(t["name"] for t in self.tool_events)
            tool_str = ", ".join(f"{name} \u00d7{count}" if count > 1 else name for name, count in counts.items())
            parts.append(f"\u2705 {tool_str}")
        if self.cost_usd is not None:
            parts.append(f"\U0001f4b0 ${self.cost_usd:.4f}")
        summary = "<i>" + " | ".join(parts) + "</i>" if parts else ""
        if self.thinking_text:
            truncated = html.escape(self.thinking_text[:THINKING_CONTENT_MAX])
            if len(self.thinking_text) > THINKING_CONTENT_MAX:
                truncated += "..."
            summary += f"\n<tg-spoiler>{truncated}</tg-spoiler>"
        return summary

    def build_final_response_only(self) -> str:
        """Build final HTML for just the response text (no tools/thinking). Used in two-message mode."""
        parts = []
        text = self.text_buffer.strip()
        if text:
            parts.append(convert_markdown_to_html(text))
        else:
            parts.append("<i>(no response)</i>")

        footer_parts = []
        if self.turn_number > 0:
            footer_parts.append(f"Turn {self.turn_number}")
        if self.cost_usd is not None:
            footer_parts.append(f"\U0001f4b0 ${self.cost_usd:.4f}")
        if footer_parts:
            parts.append("\n" + " | ".join(footer_parts))

        return "\n\n".join(parts)

    def build_display_text(self) -> str:
        """Compose the visual message from current state. Returns HTML."""
        parts = []

        # Thinking lane
        if self.state == self.THINKING and self.thinking_start:
            elapsed = time.time() - self.thinking_start
            parts.append(f"\U0001f9e0 <i>Thinking... ({elapsed:.0f}s)</i>")
        elif self.thinking_elapsed is not None:
            parts.append(f"\U0001f9e0 <i>Thought for {self.thinking_elapsed:.1f}s</i>")

        # Tool lanes
        for tool in self.tool_events:
            parts.append(self._format_tool_lane(tool))

        # Separator
        if parts and self.text_buffer.strip():
            parts.append("\u2500" * 30)

        # Response text
        text = self.text_buffer.strip()
        if text:
            if len(text) > MAX_DISPLAY_LEN:
                text = "...\n" + text[-MAX_DISPLAY_LEN:]
            text = convert_markdown_to_html(text)
            if self.state == self.STREAMING:
                text += " \u2588"
            parts.append(text)

        # Cost footer
        if self.state == self.DONE and self.cost_usd is not None:
            parts.append(f"\n\U0001f4b0 ${self.cost_usd:.4f}")

        if not parts:
            return "\U0001f9e0 <i>Thinking...</i>"

        return "\n\n".join(parts)

    def should_edit(self) -> bool:
        """Check if we should send an edit (throttle)."""
        now = time.time()
        if now - self.last_edit_time < EDIT_INTERVAL:
            return False
        current_text = self.build_display_text()
        if current_text == self.last_edit_text:
            return False
        return True

    def build_final_message(self) -> str:
        """Build the final HTML-formatted message for a completed response."""
        parts = []

        # Thinking
        if self.thinking_elapsed is not None:
            parts.append(f"\U0001f9e0 <i>Thought for {self.thinking_elapsed:.1f}s</i>")

        if self.thinking_text:
            truncated = html.escape(self.thinking_text[:THINKING_CONTENT_MAX])
            if len(self.thinking_text) > THINKING_CONTENT_MAX:
                truncated += "..."
            parts.append(f"<tg-spoiler>{truncated}</tg-spoiler>")

        # Tools
        for tool in self.tool_events:
            name = tool["name"]
            summary = self._tool_input_summary(name, tool.get("input_json", {}))
            duration = tool.get("duration", 0)
            output_lines = tool.get("output_lines", 0)
            is_error = tool.get("is_error", False)

            if is_error:
                icon = "\u274c"
                status_text = "Error"
            else:
                icon = "\u2705"
                status_text = f"Done ({duration:.1f}s)"
                if output_lines:
                    status_text += f" \u00b7 {output_lines} lines"

            tool_line = f"{icon} <b>{html.escape(name)}</b>"
            if summary:
                tool_line += f"\n   <code>{html.escape(summary)}</code>"
            tool_line += f"\n   {status_text}"
            parts.append(tool_line)

        # Separator
        if parts and self.text_buffer.strip():
            parts.append("\u2500" * 30)

        # Main text with markdown conversion
        text = self.text_buffer.strip()
        if text:
            parts.append(convert_markdown_to_html(text))
        else:
            parts.append("<i>(no response)</i>")

        # Cost
        footer_parts = []
        if self.turn_number > 0:
            footer_parts.append(f"Turn {self.turn_number}")
        if self.cost_usd is not None:
            footer_parts.append(f"\U0001f4b0 ${self.cost_usd:.4f}")
        if footer_parts:
            parts.append("\n" + " | ".join(footer_parts))

        return "\n\n".join(parts)
