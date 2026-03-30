"""Authorization decorator for Telegram handlers."""

import functools
from .config import ALLOWED_USER_ID


def authorized(func):
    """Decorator that restricts handler to ALLOWED_USER_ID."""
    @functools.wraps(func)
    async def wrapper(update, context):
        user = update.effective_user
        if not user or user.id != ALLOWED_USER_ID:
            return
        return await func(update, context)
    return wrapper
