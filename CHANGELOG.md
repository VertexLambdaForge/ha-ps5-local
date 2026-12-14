# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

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
