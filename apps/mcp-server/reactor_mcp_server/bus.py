# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""The seam between who says something happened and the streams that tell it.

A server pushes to the clients connected to **this** process. With several
replicas of a server, what is published on one must reach the streams open on
another: that is a :class:`Bus`. The default, :class:`MemoryBus`, reaches the
streams of this process and nothing else; a deployment with several replicas
contributes one that carries each message to every replica (a pub/sub of its
own) and calls the listeners of each.

The contract is small, and the first line of it is the one that matters:

* :meth:`Bus.publish` **never waits** — not for a client, not for a network.
  A shared bus hands the message to a sender of its own and returns.
* Listeners are synchronous, are called on the server's event loop, and do
  not raise.
* What is published is plain data (:class:`~reactor_mcp_server.extensions.events.Event`,
  :class:`~reactor_mcp_server.extensions.events.Revocation`, a
  :class:`~reactor_mcp_server.extensions.tasks.TaskRecord`): a shared bus
  writes it as it likes.

@module reactor_mcp_server.bus
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Protocol

logger = logging.getLogger(__name__)

#: What a bus calls for each message.
Listener = Callable[[Any], None]


class Bus(Protocol):
    """Fan-out between publishers and the streams of every replica."""

    def publish(self, message: Any) -> None:
        """Hand `message` to every listener, of this replica and the others.
        Never waits."""
        ...

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Register `listener`; the answer unregisters it, any number of
        times."""
        ...


class MemoryBus:
    """A bus of this process: listeners are called in turn, at once."""

    def __init__(self) -> None:
        # Keyed by a token of its own: the same callable may listen twice.
        self._listeners: dict[object, Listener] = {}

    def publish(self, message: Any) -> None:
        for listener in tuple(self._listeners.values()):
            try:
                listener(message)
            except Exception:  # noqa: BLE001 - one listener never starves the rest
                logger.exception("A bus listener raised")

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        token = object()
        self._listeners[token] = listener

        def unsubscribe() -> None:
            self._listeners.pop(token, None)

        return unsubscribe
