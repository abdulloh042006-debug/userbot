"""Owner-only authorization.

The check runs on every privileged command (never cached per chat) and compares the
sender's numeric Telegram ID, never a username or display name. Denials are generic so
they reveal nothing about the system.
"""

from __future__ import annotations

DENIAL_MESSAGE = "Not available."


class UnauthorizedError(Exception):
    """Raised for any non-owner attempt. The message is deliberately generic."""

    def __init__(self) -> None:
        super().__init__(DENIAL_MESSAGE)


class OwnerAuthorizer:
    def __init__(self, owner_telegram_id: int) -> None:
        if isinstance(owner_telegram_id, bool) or owner_telegram_id <= 0:
            raise ValueError("owner_telegram_id must be a positive integer")
        self._owner_id = owner_telegram_id

    def is_owner(self, sender_id: object) -> bool:
        # bool is an int subclass (True == 1); strings such as "123" must never match.
        if isinstance(sender_id, bool) or not isinstance(sender_id, int):
            return False
        return sender_id == self._owner_id

    def require_owner(self, sender_id: object) -> None:
        if not self.is_owner(sender_id):
            raise UnauthorizedError
