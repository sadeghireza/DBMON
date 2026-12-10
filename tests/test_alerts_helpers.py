"""Shared fake Telegram sender for the alert tests."""

from __future__ import annotations


class FakeSender:
    """Collect messages instead of calling Telegram."""

    def __init__(self, fail: bool = False) -> None:
        self.messages: list[str] = []
        self.fail = fail

    def __call__(self, token: str, chat_id: str, text: str) -> None:
        if self.fail:
            raise OSError("network down")
        self.messages.append(text)
