# Telegram Claude Bot — Research Notes

## Existing Projects

### RichardAtCT/claude-code-telegram
- https://github.com/RichardAtCT/claude-code-telegram
- Full Claude Code bridge to Telegram
- Uses `claude-agent-sdk` with `ClaudeSDKClient` for async streaming, CLI fallback via subprocess
- Session persistence in SQLite per user+directory
- Verbosity levels (0-2) control tool usage visibility
- Multi-layer auth, rate limiting with token bucket, directory sandboxing

### AllTheMachines/claude-telegram-gsd
- https://github.com/AllTheMachines/claude-telegram-gsd
- Real partial streaming — text appears progressively
- Supports voice, photos, documents
- Full GSD workflow integration

### linuz90/claude-telegram-bot
- https://github.com/linuz90/claude-telegram-bot
- Real-time response handling, tool usage visibility
- Supports text, voice, photos, documents, audio, video

### roombawulf/claudegram
- https://github.com/roombawulf/claudegram
- Streaming module for Telegram message editing
- Integrated with Anthropic SDK for caching and streaming

### OpenClaw
- https://openclaw.ai/ | https://docs.openclaw.ai/channels/telegram
- Peter Steinberger, Nov 2025
- Runs locally, connects to Claude via Anthropic API
- Progressive message editing, "answer lanes" and "reasoning lanes"
- First to fully support `sendMessageDraft` (Bot API 9.5)

### Anthropic Official
- https://github.com/anthropics/claude-plugins-official/tree/main/external_plugins/telegram
- Official MCP server connecting Telegram to Claude Code
- Provides tools for replying, reacting, editing messages

## Claude Code CLI Streaming

### Command
```bash
claude -p "prompt" --output-format stream-json --verbose --include-partial-messages
```

### NDJSON Event Types
```json
{"type":"system","subtype":"init","cwd":"/root","session_id":"...","tools":[...]}
{"type":"stream_event","event":{"type":"message_start","message":{...}}}
{"type":"stream_event","event":{"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}}
{"type":"stream_event","event":{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"token"}}}
{"type":"stream_event","event":{"type":"content_block_stop","index":0}}
{"type":"stream_event","event":{"type":"message_delta","delta":{"stop_reason":"end_turn"}}}
{"type":"stream_event","event":{"type":"message_stop"}}
{"type":"assistant","message":{...}}
{"type":"result","subtype":"success","result":"...","session_id":"...","cost_usd":...}
```

### Extracting streaming text
```bash
claude -p "prompt" --output-format stream-json --verbose --include-partial-messages | \
  jq -rj 'select(.type == "stream_event" and .event.delta.type? == "text_delta") | .event.delta.text'
```

### Key flags
- `--resume [session_id]` — resume conversation
- `--continue` — resume most recent
- `--session-id <uuid>` — use specific session
- `--include-partial-messages` — emit token-by-token deltas
- `--verbose` — required for stream-json events to emit
- `--allowedTools "Tool1,Tool2"` — auto-approve tools

## Telegram Bot API: sendMessageDraft

### Available since Bot API 9.5 (March 2026)
- Native real-time streaming without `editMessageText` workarounds
- Progressive message updates — text appears character-by-character
- No rate limiting issues like with editMessageText

### Parameters
- `chat_id` (Integer/String) — target chat
- `text` (String) — message text (grows with each call)
- `parse_mode` (String, optional) — "HTML", "Markdown", "MarkdownV2"
- `entities` (Array, optional) — formatting entities
- `reply_parameters` (Object, optional) — for replies

### Usage pattern
```
Call 1: sendMessageDraft(chat_id, text="Hello")        → Shows "Hello"
Call 2: sendMessageDraft(chat_id, text="Hello world")   → Animates to "Hello world"
Call 3: sendMessageDraft(chat_id, text="Hello world!")   → Animates to "Hello world!"
Final:  sendMessage(chat_id, text="Hello world!")        → Commits the message
```

### python-telegram-bot 22.7
- Has `send_message_draft` / `sendMessageDraft` support ✅

## Rate Limits

| Scenario | Limit |
|----------|-------|
| Same chat messages | ~1 msg/sec |
| Different chats | ~30 msg/sec |
| sendMessageDraft | More lenient (dedicated streaming method) |
| editMessageText (legacy) | ~30 edits/sec global, recommend 2-3/sec per message |

## Formatting Best Practices

- Use HTML parse mode (`<pre>`, `<code>`, `<b>`, `<i>`) — more reliable than MarkdownV2
- Don't send incomplete Markdown during streaming (causes parse errors)
- For streaming: send plain text in drafts, apply formatting in final `send_message`
- Max message length: 4096 UTF-8 characters
- Split long responses into multiple messages or send as document attachment
