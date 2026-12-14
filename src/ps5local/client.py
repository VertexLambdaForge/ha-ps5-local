"""High-level client: one console, one registration, safe power operations.

This is what the Home Assistant coordinator and entity talk to. It adds the policy the raw
functions deliberately do not have: idempotent power commands, one session at a time, and a
final status that tells the caller what actually happened.
"""

from __future__ import annotations

import asyncio
import logging

from . import ddp
from .errors import Ps5AuthError, Ps5ConnectionError
from .models import HostState, HostStatus, Registration
from .session import async_standby

_LOGGER = logging.getLogger(__name__)


class Ps5Client:
    """Talks to a single PS5 by IP address."""

    def __init__(
        self,
        host: str,
        registration: Registration | None = None,
        *,
        ddp_port: int = ddp.DDP_PORT,
        rp_port: int = 9295,
        expected_host_id: str | None = None,
    ) -> None:
        self.host = host
        self._expected_host_id = expected_host_id.upper() if expected_host_id else None
        self._registration = registration
        self._ddp_port = ddp_port
        self._rp_port = rp_port
        # A half-finished Remote Play session makes the console refuse the next one for a
        # while, so power commands never overlap.
        self._lock = asyncio.Lock()

    def _require_registration(self) -> Registration:
        if self._registration is None:
            raise Ps5AuthError("this console is not registered")
        return self._registration

    def _check_identity(self, status: HostStatus) -> None:
        """Refuse to send credentials to a device that is not the registered console.

        ``host-id`` is not authenticated (a hostile device can copy it), so this only stops the
        accidental cases: a reassigned address, or another console answering at the old one.
        """
        if (
            self._expected_host_id
            and status.host_id
            and status.host_id.upper() != self._expected_host_id
        ):
            raise Ps5ConnectionError("the device at this address is not the registered console")

    async def async_status(self) -> HostStatus:
        """Current state via DDP (``OFF`` when the console does not answer)."""
        return await ddp.async_search(self.host, port=self._ddp_port)

    async def async_wake(self, *, timeout: float = 45.0) -> HostStatus:
        """Turn the console on from standby. No-op if it is already on.

        WAKEUP is re-sent while waiting, because the console can ignore it right after it
        entered standby. Returns the last status; the caller checks ``.state``.
        """
        registration = self._require_registration()
        async with self._lock:
            status = await self.async_status()
            self._check_identity(status)
            if status.state is HostState.ON:
                return status
            try:
                return await ddp.async_wake_and_wait(
                    self.host,
                    registration.regist_key,
                    port=self._ddp_port,
                    timeout=timeout,
                )
            except ValueError as err:  # unusable stored key (corrupt entry)
                raise Ps5AuthError("the stored registration is malformed") from err

    async def async_standby(self, *, timeout: float = 30.0) -> HostStatus:
        """Put the console in standby. No-op unless it is on.

        Raises :class:`Ps5BusyError` if another Remote Play client holds the session and
        :class:`Ps5AuthError` if the registration was revoked. Never retries a busy console.
        """
        registration = self._require_registration()
        async with self._lock:
            status = await self.async_status()
            self._check_identity(status)
            if status.state is not HostState.ON:
                _LOGGER.debug("standby skipped: console is %s", status.state.value)
                return status
            await async_standby(self.host, registration, port=self._rp_port)
            return await ddp.async_wait_for_state(
                self.host, HostState.STANDBY, port=self._ddp_port, timeout=timeout
            )
