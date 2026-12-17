"""High-level client: one console, one registration, safe power operations.

This is what the Home Assistant coordinator and entity talk to. It adds the policy the raw
functions deliberately do not have: idempotent power commands, one session at a time, and a
final status that tells the caller what actually happened.
"""

from __future__ import annotations

import asyncio
import logging

from . import ddp
from .errors import Ps5AuthError, Ps5ConnectionError, Ps5ProtocolError
from .models import HostState, HostStatus, Registration
from .session import async_standby

_LOGGER = logging.getLogger(__name__)

# How often a silent console is asked again before a WAKEUP may be sent.
_SILENT_POLL_INTERVAL = 1.0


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

        Only answers are checked (a silent address is handled by the callers). An answer without
        a ``host-id`` is refused too. ``host-id`` is not authenticated (a hostile device can copy
        it), so this stops the accidental cases: a reassigned address, or another console
        answering at the old one.
        """
        if self._expected_host_id is None or status.state is HostState.OFF:
            return
        if status.host_id is None or status.host_id.upper() != self._expected_host_id:
            raise Ps5ConnectionError("the device at this address is not the registered console")

    async def async_status(self) -> HostStatus:
        """Current state via DDP (``OFF`` when the console does not answer)."""
        return await ddp.async_search(self.host, port=self._ddp_port)

    async def _answer_before(self, deadline: float) -> HostStatus:
        """Poll until something answers at the address, or ``deadline`` (loop time) passes.

        Garbage and transient socket errors count as silence. Credentials go out only after the
        console has answered as itself, so a silent address never receives a WAKEUP.
        """
        loop = asyncio.get_running_loop()
        while True:
            remaining = deadline - loop.time()
            try:
                status = await ddp.async_search(
                    self.host,
                    port=self._ddp_port,
                    timeout=min(ddp.DEFAULT_TIMEOUT, max(0.1, remaining)),
                )
            except (Ps5ProtocolError, Ps5ConnectionError) as err:
                if isinstance(err, Ps5ConnectionError) and remaining <= 0:
                    raise
                _LOGGER.debug("no usable answer yet: %s", err)
                status = HostStatus.off()
            remaining = deadline - loop.time()
            if status.state is not HostState.OFF or remaining <= 0:
                return status
            await asyncio.sleep(min(_SILENT_POLL_INTERVAL, remaining))

    async def async_wake(self, *, timeout: float = 45.0) -> HostStatus:
        """Turn the console on from standby. No-op if it is already on.

        The console must answer as itself before WAKEUP is sent; while it is silent (it is for
        a while right after entering standby) this keeps polling. WAKEUP is re-sent while
        waiting, because the console can ignore it right after it entered standby. The whole
        call ends at ``timeout``. Returns the last status; the caller checks ``.state``.
        """
        registration = self._require_registration()
        ddp.check_timeout(timeout)
        async with self._lock:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            status = await self._answer_before(deadline)
            self._check_identity(status)
            if status.state is not HostState.STANDBY:
                return status  # already on, or never answered: nothing was sent
            try:
                status = await ddp.async_wake_and_wait(
                    self.host,
                    registration.regist_key,
                    port=self._ddp_port,
                    timeout=max(0.0, deadline - loop.time()),
                )
            except ValueError as err:  # unusable stored key (corrupt entry)
                raise Ps5AuthError("the stored registration is malformed") from err
            self._check_identity(status)
            return status

    async def async_standby(self, *, timeout: float = 30.0) -> HostStatus:
        """Put the console in standby. No-op unless it is on.

        Raises :class:`Ps5BusyError` if another Remote Play client holds the session and
        :class:`Ps5AuthError` if the registration was revoked. Never retries a busy console.
        """
        registration = self._require_registration()
        ddp.check_timeout(timeout)
        async with self._lock:
            status = await self.async_status()
            self._check_identity(status)
            if status.state is not HostState.ON:
                _LOGGER.debug("standby skipped: console is %s", status.state.value)
                return status
            await async_standby(self.host, registration, port=self._rp_port)
            status = await ddp.async_wait_for_state(
                self.host, HostState.STANDBY, port=self._ddp_port, timeout=timeout
            )
            self._check_identity(status)
            return status
