"""Media download and prompt building for Telegram file attachments."""

import os
import re
import time
import uuid

from .config import DOWNLOAD_DIR, log


async def download_telegram_file(file_obj, original_name=None, extension=None) -> str:
    """Download a Telegram file to disk. Returns the local file path."""
    timestamp = int(time.time())
    unique = uuid.uuid4().hex[:8]
    if original_name:
        safe_name = re.sub(r'[^\w.\-]', '_', original_name)
        filename = f"{timestamp}_{unique}_{safe_name}"
    elif extension:
        filename = f"{timestamp}_{unique}{extension}"
    else:
        filename = f"{timestamp}_{unique}"

    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    path = os.path.join(DOWNLOAD_DIR, filename)

    # Validate resolved path stays inside DOWNLOAD_DIR
    real_path = os.path.realpath(path)
    if not real_path.startswith(os.path.realpath(DOWNLOAD_DIR)):
        raise ValueError("Invalid file path")

    tg_file = await file_obj.get_file(read_timeout=30, connect_timeout=15)
    await tg_file.download_to_drive(path, read_timeout=60, connect_timeout=15)
    log.info("Downloaded file to %s (%s)", path, original_name or extension or "unknown")
    return path


async def download_voice_file(voice_or_audio) -> str:
    """Download a voice/audio message and return the file path."""
    return await download_telegram_file(voice_or_audio, extension=".ogg")


def build_voice_prompt(file_path: str, caption: str = "") -> str:
    """Build a prompt for a voice message."""
    prompt = f"The user sent a voice message. The audio file has been saved to: {file_path}\n"
    prompt += "Please listen to/process this audio and respond to the user's request."
    if caption:
        prompt += f"\n\nThe user also included this text: {caption}"
    return prompt


def build_media_prompt(text: str, file_paths: list[tuple[str, str]]) -> str:
    """Build a prompt that tells Claude about downloaded files."""
    parts = []
    for path, desc in file_paths:
        if desc == "PDF document":
            parts.append(
                f'The user sent a PDF document. It has been saved to: {path}\n'
                f'Use the Read tool to examine this PDF. For large PDFs (more than 10 pages), '
                f'use the pages parameter (e.g., pages="1-10") to read in chunks of up to 20 pages at a time.'
            )
        else:
            parts.append(
                f'The user sent a {desc}. It has been saved to: {path}\n'
                f'Use the Read tool to examine this file.'
            )
    if text:
        parts.append(text)
    elif len(file_paths) == 1:
        parts.append(f'Please examine and describe this {file_paths[0][1]}.')
    else:
        parts.append('Please examine and describe these files.')
    return '\n\n'.join(parts)
