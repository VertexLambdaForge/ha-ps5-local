# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Use GitHub's private reporting instead:
*Security* tab of this repository → *Report a vulnerability*.

Include what you found, how to reproduce it and the version you tested. You will get an answer as soon as
the maintainer can look at it; this is a hobby project, so there is no response-time guarantee.

## Scope and notes

- The integration talks to a PlayStation 5 on your local network. It stores the console's pairing keys in the
  Home Assistant config entry (like other integrations store their credentials) and never your PSN password,
  PSN token or PIN.
- Diagnostics are redacted, but **review any log or diagnostics file before posting it publicly**: remove IP
  addresses, host names and identifiers you do not want to share.
- The local protocol is not authenticated for state queries: a device on your network can answer them. Do not
  rely on this integration for anything safety-critical.
- **Address changes.** A configured console is never moved to a new address automatically. When DHCP discovery
  sees it at another address while its saved address is silent, Home Assistant shows a card asking you to confirm
  the new address; check it on the console (*Settings → Network → Connection Status*) before confirming. The MAC
  address is not used as proof: the console's `host-id` is its MAC address and anyone can read it with one query.
- **Identity check.** Before sending credentials the integration checks that the device at the saved address
  answers with the registered `host-id`; a silent address never receives a wake-up packet. This stops accidental
  cases (a reassigned address, another console), but a hostile device on the same segment can copy a `host-id`.
  Keep the console and Home Assistant on a network segment you control.
- **Discovery and pairing** rely on unauthenticated broadcast/UDP answers, and the console's own registration
  exchange is weak (see the README). Treat pairing as something to do on a trusted network.
