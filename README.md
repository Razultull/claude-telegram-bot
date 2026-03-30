# Claude Code Telegram Bot

A Telegram bot that mirrors the Claude Code CLI experience — streaming responses, tool visibility, rich formatting, and session management, all from your phone.

## Features

- **Streaming responses** — text appears progressively via message editing, with a blinking cursor
- **Tool visibility** — see what tools Claude is using (Bash, Read, Edit, Grep, etc.) with input summaries and durations
- **Thinking indicator** — shows elapsed thinking time with live timer
- **Rich formatting** — markdown converted to Telegram-compatible HTML (code blocks, bold, italic, links, lists, blockquotes)
- **Smart message splitting** — long responses split at natural boundaries, preserving code blocks
- **Media support** — send photos, PDFs, and documents for Claude to analyze
- **Shell commands** — prefix with `!` to run commands directly (e.g., `!docker ps`)
- **Session management** — persistent sessions with resume, cost tracking, and export
- **Stop button** — inline keyboard button to interrupt responses mid-stream

## Prerequisites

- Python 3.12+
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) installed and authenticated
- A Telegram bot token from [@BotFather](https://t.me/BotFather)
- Your Telegram user ID (get it from [@userinfobot](https://t.me/userinfobot))

## Quick Start

```bash
git clone https://github.com/youruser/claude-telegram-bot.git
cd claude-telegram-bot

# Install dependencies
pip install -r requirements.txt

# Configure
cp .env.example .env
# Edit .env with your bot token and user ID

# Run
python -m claude_telegram_bot
```

## Configuration

Set these in `.env` or as environment variables:

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `TELEGRAM_BOT_TOKEN` | Yes | — | Bot token from @BotFather |
| `TELEGRAM_ALLOWED_USER_ID` | Yes | — | Your Telegram user ID |
| `SESSIONS_FILE` | No | `~/.telegram_bot_sessions.json` | Session persistence file |
| `DOWNLOAD_DIR` | No | `~/telegram_downloads` | Where media files are saved |
| `CLAUDE_CMD` | No | `claude` | Path to Claude CLI binary |
| `EDIT_INTERVAL` | No | `0.15` | Min seconds between message edits |
| `OVERALL_TIMEOUT` | No | None | Max seconds per request |

## Commands

| Command | Description |
|---------|-------------|
| `/start` | Welcome message |
| `/new` | Start a fresh Claude session |
| `/status` | Session info, request count, cumulative cost |
| `/export` | Export conversation as JSON file |
| `/cancel` | Cancel the active request |
| `/help` | Full command reference |
| `!command` | Run a shell command directly |

## Deployment (systemd)

```bash
# Copy service file
sudo cp deploy/telegram-bot.service /etc/systemd/system/

# Enable and start
sudo systemctl daemon-reload
sudo systemctl enable telegram-bot
sudo systemctl start telegram-bot

# Check logs
journalctl -u telegram-bot -f
```

## Project Structure

```
claude_telegram_bot/
├── __init__.py
├── __main__.py           # Entrypoint
├── config.py             # Environment-based configuration
├── auth.py               # @authorized decorator
├── session.py            # Session persistence (JSON)
├── claude.py             # StreamingClaudeSession (subprocess wrapper)
├── state.py              # MessageState (response lifecycle)
├── formatting.py         # Markdown-to-HTML + message splitting
├── telegram_helpers.py   # Safe edit/send with retries and fallbacks
├── media.py              # File download and prompt building
├── streaming.py          # Core streaming event loop
├── handlers.py           # Telegram command/message handlers
└── cleanup.py            # Periodic session and file cleanup
```

## Security

This is a **single-user bot** — all handlers are restricted to `TELEGRAM_ALLOWED_USER_ID`. The `!` shell command feature executes as the bot's OS user.

**Before publishing:** ensure your `.env` file is in `.gitignore` and never commit tokens or credentials.

## Docs

- [Implementation Milestones](docs/milestones.md)
- [Research Notes](docs/research.md)
