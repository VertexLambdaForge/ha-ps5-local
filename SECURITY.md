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
- **Address changes.** A configured console is moved to a new address by DHCP discovery only if the announcement
  carries the MAC address the console reported when it was paired and the old address no longer answers as that
  console. Before sending credentials the integration also checks that the device at the saved address reports the
  registered `host-id`; this stops accidental cases but a hostile device on the same segment can copy a `host-id`.
  Keep the console and Home Assistant on a network segment you control.
- **Discovery and pairing** rely on unauthenticated broadcast/UDP answers, and the console's own registration
  exchange is weak (see the README). Treat pairing as something to do on a trusted network.
