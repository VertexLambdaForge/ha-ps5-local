# PlayStation 5 (local) for Home Assistant

Local (no Sony cloud) Home Assistant integration for the PS5: **power state, turn on and rest mode**.
Everything after setup is unicast to the console's IP, so it works across VLANs (the optional
search by broadcast, below, only sees your own network segment).

> **Status:** unofficial **beta** (`0.1.0`). Tested on a real PS5 with Home Assistant 2026.12 (see
> *Known limitations*). Not affiliated with, endorsed or sponsored by Sony Interactive Entertainment;
> "PlayStation" and "PS5" are trademarks of Sony Interactive Entertainment Inc.

## What you get

| Entity | Values | Notes |
| --- | --- | --- |
| `media_player.<console>` | `on`, `off` | `turn_on` wakes the console, `turn_off` puts it in rest mode |
| `sensor.<console>_power_state` | `on`, `standby`, `off` | `standby` = rest mode, `off` = unreachable or unplugged |
| `binary_sensor.<console>_power` | `on`, `off` | `on` only while the console is on (rest mode and off both read `off`) |

The PS5 does **not** report the running game over the local network, so there is no title or cover art here
(`MediaPlayerState.STANDBY` is also deprecated in Home Assistant, hence the separate sensor).

## Requirements

- Home Assistant 2026.10 or newer, with a route to the console (fixed IP recommended).
- On the PS5 (needed for control; read-only mode needs no pairing, though telling rest mode from off
  probably also needs the console to keep its network on in rest mode — not yet verified on hardware): **Settings → System → Remote Play** →
  *Enable Remote Play*, and **Settings → System → Power Saving → Features Available in Rest Mode** →
  enable *Stay Connected to the Internet* and *Enable Turning on PS5 from Network*.
- Firewall between Home Assistant and the console:

| Port | Protocol | Use |
| --- | --- | --- |
| 9302 | UDP | state polling (DDP) and wake-up |
| 9295 | TCP | Remote Play control session (rest mode) and pairing |
| 9295 | UDP | only while pairing (the console answers from/to this port) |

## Install (HACS custom repository)

1. HACS → ⋮ → *Custom repositories* → add this repository, category *Integration*.
2. Install **PlayStation 5 (local)** and restart Home Assistant.
3. *Settings → Devices & services → Add integration → PlayStation 5 (local)*.

## Discovery

When a Sony device gets a DHCP lease, Home Assistant asks the console itself (DDP) whether it is a PS5 and,
if so, offers it under *Discovered* so you only confirm and pair. If a console that is already configured shows
up at a new IP address while its saved address is silent, a *Discovered* card asks you to confirm the new
address (it never moves on its own; see *Security notes*). One you *Ignore* is not offered again by DHCP, but
the search with both fields empty still finds it.
Limit: Home Assistant only sees DHCP traffic of its own network segment, so a console on another VLAN is not
discovered this way: add it by IP address.

## Find the console

The first setup step has two optional fields, *IP address* and *Network range to search*. Fill in at most
one of them:

- **Both empty: search this network.** The integration sends one DDP `SRCH` broadcast (UDP port 9302) on
  every network interface of the Home Assistant host and lists the PS5 consoles that answer; pick yours.
  Nothing has to be typed, but a broadcast does not cross VLANs or routers: only consoles in the **same
  network segment** as Home Assistant answer. If none does, the form says so; type a range instead.
- **IP address:** the exact address of the console (it may be on or in rest mode).
- **Network range (CIDR)**, such as `192.0.2.0/24`, for a console on another VLAN. The integration sends one
  small unicast UDP packet (DDP `SRCH`, port 9302) to each address of the range, at most 250 per second,
  and lists the consoles that answer. Rules: private IPv4 ranges only (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), at most 1024 addresses (`/22`). Use it
  only on your own network.

Consoles that are already configured are not listed. Both searches are available from the command line:
`python -m ps5local discover [broadcast address ...]` (default `255.255.255.255`) and
`python -m ps5local scan 192.0.2.0/24`.

## Pairing

1. Enter the console's IP address (it may be on or in rest mode), or find it as described above.
2. **PSN account ID.** If the official *PlayStation Network* integration is already configured and loaded,
   its account is offered automatically (only its account ID is read; its token never is). Otherwise type
   your **numeric** PSN account ID (not your online ID).
3. On the console open **Settings → System → Remote Play → Link Device** and enter the 8-digit PIN within
   about 5 minutes.

If the console rejects the stored pairing, a *re-authentication* flow asks for a new PIN. State polling
(DDP) needs no pairing, so a revoked pairing is not noticed by polling. `turn_off` opens a Remote Play
session and is where a rejection shows up; `turn_on` only sends a `WAKEUP`, so with a revoked pairing it
may simply end in a timeout error. A missing stored pairing is detected at startup.
(What the console answers to a revoked pairing is still unverified.) The account ID and the PIN are never stored.

## Read-only mode (no pairing)

Reading the state needs no credentials, so pairing is optional. After entering the IP address the setup asks:

- **Full control** — pair with the console as above; you get every entity, including the `media_player`.
- **Read-only state** — the entry is created right away: no PSN account ID, no PIN, nothing secret is stored.
  You get `sensor.<console>_power_state` and `binary_sensor.<console>_power`, but no `media_player`
  (without a pairing the console cannot be woken or put to rest). Handy for automations that only react
  to the console turning on or going to rest.

To upgrade later, open the integration → ⋮ → *Reconfigure* → *Pair now to turn it on and off*, then follow
the pairing steps. The existing entities keep their IDs and the `media_player` appears. A read-only entry is
never asked to re-authenticate (there is no pairing to revoke).

## Behaviour worth knowing

- Waking takes about 10 s and putting the console to rest about 9 s (measured). The service call blocks
  until the console reaches the target state, up to 45 s (wake) or about 40 s (rest). `WAKEUP` is re-sent
  while waiting, because the console can ignore it right after entering rest mode.
- If another device is using Remote Play, `turn_off` is designed to fail with a clear message and not retry
  (covered by simulated tests; **not yet verified on a real console**).
- `turn_on` on an already-on console and `turn_off` on a console that is not on are no-ops.
- A console that does not answer is `off` — no errors in the log. The PS5 also goes silent while it changes
  power state (measured: 12-40 s after entering rest mode, with `standby` answers in between), so silence right
  after a known state keeps that state for 60 s before the console is reported as `off`; an actual answer is
  reported immediately. Unplugging the console therefore shows `off` after about a minute. If its smart plug is switched off,
  it cannot be woken over the network.
- Polling interval: *Configure* on the integration (default 5 s, 2–60 s).

## Security notes

- **Pair on a trusted network.** Registration is a protocol of the console, not of this project: the 8-digit
  PIN and the keys travel with a weak, unauthenticated exchange, and anyone who can capture that traffic can
  recover the PIN offline in minutes. Pair from the same, trusted network, with the *Link Device* screen open
  only while you do it.
- **Check what you pair with.** Discovery (DHCP, broadcast, range search) does not authenticate the console:
  confirm that the address and name shown are yours before entering the PIN.
- **Address changes need your confirmation.** If DHCP sees the console at a new address while the saved one is
  silent, a discovery card asks before anything moves. Confirm only after checking the address on the console
  (*Settings → Network → Connection Status*). You can also change it yourself with *Reconfigure*.
- **The pairing keys are stored like any Home Assistant credential**, in plain text in the config entry and in
  every Home Assistant backup. Use encrypted backups. If you remove the integration or pair again, also remove
  the old linked device on the console if it lists one (the exact menu may vary).
- A console on the same network segment can answer state queries with false data; do not use this integration
  for anything safety-critical. See `SECURITY.md`.

## Known limitations

Tested on one PS5 (current firmware as of December 2026) with Home Assistant 2026.12: pairing, turn on
(~10-13 s), rest mode (~8-9 s), state polling across VLANs, restarting Home Assistant without pairing again,
the network-range search and the handling of the console's silent periods. **Not yet tested on real hardware**
(covered only by simulated tests):

- DHCP discovery and the address-change confirmation (and whether every PS5 uses a `ps5-*` DHCP host name).
- The broadcast search (both fields empty).
- Read-only mode on a real installation.
- A console that loses power: it should read `off` after about a minute.
- Rest mode while another device uses Remote Play (should fail with a clear message).
- A pairing removed on the console: an unknown key is rejected with reason `80108b26`, which asks you to pair
  again; a really removed pairing should behave the same, but this is unconfirmed.

Also: the PS5 does not report the running game over the local network; a Sony firmware update may change the
protocol without notice; `turn_on` waits up to 45 s and `turn_off` up to about 40 s for the console to reach the target state
(turning on first waits, within those 45 s, for a silent console to answer before sending anything).
Please attach the integration's **diagnostics** (already redacted) to bug reports and remove IP addresses and
names from any log you paste.

## Development

```bash
python3 -m venv .venv    && .venv/bin/pip install -e '.[dev]'
python3 -m venv .venv-ha && .venv-ha/bin/pip install pytest-homeassistant-custom-component==0.13.375 ruff==0.17.6 mypy
./scripts/test.sh                        # sync check, ruff, mypy --strict, library + integration tests
.venv/bin/python -m ps5local status <console-ip>   # library CLI (also: register, wake, standby)
```

- `src/ps5local/` — async protocol library with no Home Assistant dependency (MIT): DDP, pairing, standby.
- `custom_components/ps5_local/` — the integration. It bundles a copy of the library
  (`custom_components/ps5_local/ps5local/`, because HACS installs only that folder). **Edit `src/ps5local/` and run
  `python scripts/sync_lib.py`**; CI fails if the copy is stale.
- Library quick start:

```python
from ps5local import Ps5Client, async_register

registration = await async_register(
    "192.0.2.50", "12345678", account_id
)  # PIN + numeric account ID
client = Ps5Client("192.0.2.50", registration)  # keep registration.to_dict() secret
await client.async_status()  # HostState.ON / STANDBY / OFF, no login needed
await client.async_wake()  # no-op if already on
await client.async_standby()  # no-op unless on; Ps5BusyError if Remote Play is in use
```

## Español

Integración local (sin la nube de Sony) de Home Assistant para PS5: **estado, encendido y reposo**.

- **Entidades:** `media_player` (`on`/`off`; encender y poner en reposo) y un sensor de estado de energía
  (`on`/`standby`/`off`). La PS5 no informa del juego en curso por la red local.
- **Solo lectura:** al dar la IP puedes elegir *Solo leer el estado*: no pide cuenta PSN ni PIN y no guarda
  nada secreto; crea el sensor de estado y un `binary_sensor` de encendido, sin `media_player`. Para
  controlar la consola después: *Reconfigurar* → *Emparejar ahora para encender y apagar*.
- **Consola** (para el control completo): activa *Habilitar Uso a distancia* (Ajustes → Sistema → Uso a distancia) y, en
  Ajustes → Sistema → Ahorro de energía → Funciones disponibles en modo de reposo, *Permanecer conectado a Internet* y
  *Permitir encender la PS5 desde la red*. Los nombres exactos de los menús pueden variar según el idioma de la consola.
- **Red:** UDP 9302 y TCP 9295 desde Home Assistant hacia la consola (y UDP 9295 solo al emparejar).
- **Descubrimiento:** si la consola pide una IP por DHCP, Home Assistant la ofrece sola (la confirma preguntándole a la
  propia consola). Si una consola ya configurada aparece en otra IP, una tarjeta te pide confirmar la dirección nueva:
  compruébala antes en la consola (Ajustes → Red → Estado de la conexión). Solo ve el DHCP de su propio segmento de
  red: en otra VLAN agrégala por IP.
- **Encontrar la consola:** deja vacíos la IP y el rango para buscar en esta red: se envía un broadcast
  por cada interfaz de red de Home Assistant y se listan las consolas que respondan. Solo ve tu mismo
  segmento de red (el broadcast no cruza VLAN). Si la consola está en otra VLAN, deja vacía la IP y escribe un
  rango como `192.0.2.0/24`: se envía un paquete UDP pequeño a cada dirección (máx. 250/s, solo redes
  privadas, hasta 1024 direcciones). Úsalo solo en tu propia red. Llena como máximo uno de los dos campos.
- **Emparejar:** IP de la consola → cuenta PSN (se detecta sola si ya tienes la integración
  *PlayStation Network*; si no, escribes tu ID numérico) → PIN de **Ajustes → Sistema → Uso a distancia →
  Vincular dispositivo**. El ID de cuenta y el PIN no se guardan.

## Interoperability and legal notes

- This is an unofficial, non-commercial project. It is not affiliated with, endorsed or sponsored by Sony
  Interactive Entertainment. "PlayStation" and "PS5" are trademarks of Sony Interactive Entertainment Inc.
- Its only purpose is interoperability between Home Assistant and **your own** console: it pairs only with the
  PIN that the console itself shows, then reads the power state, turns the console on and puts it to rest.
- It does not stream video or audio, does not decrypt games or any other content, and does not talk to
  PlayStation Network (the optional PSN account ID is read from the official Home Assistant integration).
- Using an unofficial client may be against Sony's terms for the console or the PSN account; whether to use it
  is your decision and your responsibility.

## Licensing and prior art

MIT (`LICENSE`, also shipped inside `custom_components/ps5_local/`). The protocol was studied from public
sources; the registration/authentication crypto and its key tables are ported from
[playactor](https://github.com/dhleong/playactor) (ISC, © Daniel Leong) with attribution, and playactor in turn
builds on the public research of chiaki/chiaki-ng. The key tables are constants of Sony's protocol, generated
from a pinned playactor commit by `scripts/gen_keys.py` and checked by hash. No GPL/AGPL code (pyremoteplay,
chiaki-ng) is copied. Details: `src/ps5local/THIRD_PARTY_NOTICES.md`.
