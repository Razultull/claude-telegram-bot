"""Markdown-to-HTML conversion and smart message splitting for Telegram."""

import html
import re

KNOWN_LANGUAGES = {
    "python", "javascript", "typescript", "bash", "shell", "go", "rust",
    "java", "c", "cpp", "ruby", "sql", "html", "css", "json", "yaml",
    "toml", "dockerfile", "makefile",
}


def convert_markdown_to_html(text: str) -> str:
    """Convert markdown to Telegram-compatible HTML.

    Uses placeholder approach: extract code blocks first to protect them,
    then process inline formatting, then restore.
    """
    placeholders = {}
    counter = [0]

    def _placeholder(content):
        key = f"\x00PH{counter[0]}\x00"
        counter[0] += 1
        placeholders[key] = content
        return key

    # --- Pass 1: Extract fenced code blocks ---
    def replace_fenced(m):
        lang = m.group(1) or ""
        code = html.escape(m.group(2))
        if lang:
            label = f"<b>{lang}</b>\n" if lang.lower() in KNOWN_LANGUAGES else ""
            return _placeholder(f'{label}<pre><code class="language-{html.escape(lang)}">{code}</code></pre>')
        return _placeholder(f"<pre>{code}</pre>")

    text = re.sub(r"```(\w*)\n(.*?)```", replace_fenced, text, flags=re.DOTALL)

    # --- Pass 2: Extract inline code ---
    def replace_inline_code(m):
        return _placeholder(f"<code>{html.escape(m.group(1))}</code>")

    text = re.sub(r"`([^`\n]+)`", replace_inline_code, text)

    # --- Pass 3: HTML-escape remaining text (preserving placeholders) ---
    lines = text.split("\n")
    processed_lines = []
    for line in lines:
        parts = re.split(r"(\x00PH\d+\x00)", line)
        escaped_parts = []
        for part in parts:
            if part in placeholders:
                escaped_parts.append(part)
            else:
                escaped_parts.append(html.escape(part))
        processed_lines.append("".join(escaped_parts))
    text = "\n".join(processed_lines)

    # --- Pass 4: Inline formatting ---
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)
    text = re.sub(r"(?<!\w)\*([^\*\n]+?)\*(?!\w)", r"<i>\1</i>", text)
    text = re.sub(r"(?<!\w)_([^_\n]+?)_(?!\w)", r"<i>\1</i>", text)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)

    # --- Pass 5: Block-level formatting ---
    lines = text.split("\n")
    result = []
    in_blockquote = False

    for line in lines:
        stripped = line.strip()

        # Blockquotes
        if stripped.startswith("&gt; ") or stripped == "&gt;":
            content = stripped[5:] if stripped.startswith("&gt; ") else ""
            if not in_blockquote:
                result.append("<blockquote>")
                in_blockquote = True
            result.append(content)
            continue
        elif in_blockquote:
            result.append("</blockquote>")
            in_blockquote = False

        # Unordered list items
        list_match = re.match(r"^(\s*)[-*]\s+(.+)$", stripped)
        if list_match:
            indent = "  " * (len(list_match.group(1)) // 2)
            result.append(f"{indent}\u2022 {list_match.group(2)}")
            continue

        # Ordered list items
        ol_match = re.match(r"^(\s*)(\d+)\.\s+(.+)$", stripped)
        if ol_match:
            indent = "  " * (len(ol_match.group(1)) // 2)
            result.append(f"{indent}{ol_match.group(2)}. {ol_match.group(3)}")
            continue

        # Headers
        header_match = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if header_match:
            result.append(f"<b>{header_match.group(2)}</b>")
            continue

        # Links
        line = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', line)

        result.append(line)

    if in_blockquote:
        result.append("</blockquote>")

    text = "\n".join(result)

    # --- Pass 6: Restore placeholders ---
    for key, value in placeholders.items():
        text = text.replace(key, value)

    return text


def split_message_smart(text: str, max_len: int = 4000) -> list[str]:
    """Split HTML text into chunks, preserving code blocks and adding continuation markers."""
    if len(text) <= max_len:
        return [text]

    chunks = []
    remaining = text

    while remaining:
        if len(remaining) <= max_len:
            chunks.append(remaining)
            break

        split_at = _find_split_point(remaining, max_len)
        chunk = remaining[:split_at]
        remaining = remaining[split_at:].lstrip("\n")

        # Handle unclosed <pre> tags
        open_pres = chunk.count("<pre>") + chunk.count("<pre><code")
        close_pres = chunk.count("</pre>")
        if open_pres > close_pres:
            chunk += "\n</pre>"
            remaining = "<pre>\n" + remaining

        chunks.append(chunk)

    # Add continuation markers
    if len(chunks) > 1:
        for i in range(len(chunks)):
            marker = f"\n\n<i>({i + 1}/{len(chunks)})</i>"
            if i < len(chunks) - 1:
                chunks[i] += marker
            elif i > 0:
                chunks[i] = f"<i>({i + 1}/{len(chunks)})</i>\n\n" + chunks[i]

    return chunks


def _find_split_point(text: str, max_len: int) -> int:
    """Find the best point to split text at, preferring natural boundaries."""
    if len(text) <= max_len:
        return len(text)

    # Try blank line
    pos = text.rfind("\n\n", 0, max_len)
    if pos > max_len // 2:
        return pos

    # Try single newline
    pos = text.rfind("\n", 0, max_len)
    if pos > max_len // 3:
        return pos

    # Try space
    pos = text.rfind(" ", 0, max_len)
    if pos > max_len // 3:
        return pos

    return max_len
