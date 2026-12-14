"""Exceptions raised by ps5local."""

from __future__ import annotations


class Ps5Error(Exception):
    """Base class for all ps5local errors."""


class Ps5ProtocolError(Ps5Error):
    """The console sent something that does not look like a valid DDP message."""


class Ps5ConnectionError(Ps5Error):
    """The console could not be reached (network error or socket failure)."""


class Ps5RegistrationError(Ps5Error):
    """Registration with the console was rejected (bad PIN, bad account ID, ...)."""


class Ps5AuthError(Ps5Error):
    """Stored credentials were rejected by the console (registration revoked)."""


class Ps5BusyError(Ps5Error):
    """Another Remote Play client is already connected to the console."""
