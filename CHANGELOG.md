# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.1] - 2026-12-16

Security and reliability fixes from a full review of 0.1.0 (code, protocol handling, tests, licensing
and supply chain). Upgrading is recommended; no pairing again is needed.

### Security

- **A configured console is never moved to a new address automatically.** DHCP discovery now shows a card
  that asks you to confirm the new address. Before, an announcement that copied the console's `host-id`
  (which is also its MAC address) could move the entry while the console was silent, and the next command
  or pairing would have gone to that device.
- Credentials are sent only after the console answers as itself: an answer without a `host-id` is refused,
  and a silent address never receives a `WAKEUP` (turning on waits, within its time limit, for the console to
  answer first).
- State polling ignores another device answering at the saved address (it was shown as this console, with
  its name and firmware), and logs a warning once.
- Console-supplied names are escaped before they appear in setup dialogs, so a device on the network cannot
  add links, images or fake text to a discovery card.
- Host IDs are compared case-insensitively everywhere, so the same console in lower case is not offered as a
  new one.
- Text from the pairing answer (console nickname and MAC address) is cleaned and validated; pairing keys that
  could not be used later are refused at pairing time.
- Hostile HTTP answers with huge numbers, oversized DDP datagrams and endless timeouts end in a clear error
  instead of an unexpected exception or a hang.

### Fixed

- A console you ignored on the discovery card can be found again with the search (both fields empty).
- Turning the console off while it was silent no longer reports `off` at once; the 60 s grace applies.
- Restarting Home Assistant while the console is off no longer clears the device's firmware version.
- The reauthentication card title no longer shows a translation error.
- Typing a new address for a configured console now says that the address was updated.
- Waiting loops survive a transient network error and keep their time limits (`turn_on` could take 49 s).
- Names in Persian, Indic scripts and composed emoji keep their zero-width joiners.
- Library and CLI: a host name or non-canonical address is an error instead of a silent `off`; the CLI uses
  the same power logic as Home Assistant, documents its exit codes and no longer prints tracebacks.

### Changed

- The MIT `LICENSE` now ships inside `custom_components/ps5_local/`. The key tables are generated from a
  pinned playactor commit by `scripts/gen_keys.py` and checked by hash; `THIRD_PARTY_NOTICES.md` documents
  their provenance (playactor, built on chiaki research). New *Interoperability and legal notes* in the README.
- Library packaging: SPDX license `MIT AND ISC`, license files included in the wheel.
- Tests: about 110 new regression tests (identity checks, session crypto vectors, deadlines, hostile input,
  CLI, address changes, grace window).

## [0.1.0] - 2026-12-14

First public version (beta). Verified on a real PS5 with Home Assistant 2026.12:
pairing, turn on and rest mode through Home Assistant, state polling across VLANs, restart without
pairing again, the network-range search and the silent-period handling. Covered only by simulated tests so
far: DHCP discovery, the broadcast search, read-only mode on a real installation, a console that loses
power, rest mode while another device uses Remote Play, and a pairing removed on the console.

### Added

- **Local control of a PS5 without the Sony cloud**: state over DDP (UDP 9302), wake with `WAKEUP`,
  rest mode through a short Remote Play control session (TCP 9295), pairing with the on-screen PIN.
- **Entities**: `media_player` (`on`/`off`, turn on and turn off), a power-state `sensor`
  (`on`/`standby`/`off`) and a power `binary_sensor`. Rest mode is reported by the sensor because
  `MediaPlayerState.STANDBY` is deprecated in Home Assistant.
- **Read-only mode**: add a console for state only, with no pairing, no account ID and no PIN
  (only the sensors); upgrade to full control later from *Reconfigure*.
- **Finding the console**: leave the first step empty to search your own network segment by broadcast,
  type its IP address, search a network range across VLANs (RFC 1918 private IPv4 ranges only, at most
  1024 addresses, rate limited), or get it offered through DHCP discovery.
- **PSN account**: the numeric account ID is taken from the official PlayStation Network integration when it
  is set up (only `unique_id` is read, never its token); otherwise it is asked for. It and the PIN are never stored.
- Re-authentication flow, reconfiguration of the address, configurable polling interval (2-60 s),
  redacted diagnostics, English and Spanish translations.
- `ps5local`: async library with no Home Assistant dependency (MIT), CLI
  (`python -m ps5local status|register|wake|standby|scan|discover`), 100 % typed (`mypy --strict`).

- **No `off` flapping**: the console is silent for up to ~40 s around power-state changes, so silence after a
  known state keeps that state for 60 s before reporting `off`.

### Notes

- Registration crypto and constants are ported from [playactor](https://github.com/dhleong/playactor)
  (ISC); see `src/ps5local/THIRD_PARTY_NOTICES.md`.
- The PS5 does not report the running game over the local network, so there is no title or cover art.
- Known unverified behaviour on real hardware: what the console answers to a revoked pairing, and the
  case of another device using Remote Play.
