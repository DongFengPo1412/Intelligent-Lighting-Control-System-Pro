"""Bind synchronous device operations to the chat turn that requested them."""

from contextlib import contextmanager
from contextvars import ContextVar


_cancel = ContextVar("pending_chat_cancel", default=None)


@contextmanager
def pending_command(cancel):
    # Do not retain a turn in the executor or bind unrelated manual controls.
    token = _cancel.set(cancel)
    try:
        yield
    finally:
        _cancel.reset(token)


def command_cancelled():
    cancel = _cancel.get()
    return cancel is not None and cancel.is_set()


class CommandCancelled(InterruptedError):
    """A waiting turn lost ownership before its device operation."""


def check_command():
    if command_cancelled():
        raise CommandCancelled("Chat command superseded")
