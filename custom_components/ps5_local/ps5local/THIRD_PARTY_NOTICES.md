# Third-party notices

## playactor

Parts of this library port protocol logic and constants from
[playactor](https://github.com/dhleong/playactor) (`src/remoteplay/**`, `src/protocol.ts`):
the registration/authentication key derivation and key tables (`crypto.py`, `_keys.py`), the
registration request format and `SRC3`/`RES3` probe (`register.py`), the control-session handshake
and header order (`session.py`), the error reason codes, and the `WAKEUP` credential derivation (`ddp.py`).
The reference payload in `tests/lib/vectors.py` comes from playactor's test suite (generated with chiaki).

playactor declares the ISC license (`"license": "ISC"` in its `package.json`, author Daniel Leong).
ISC License text:

```
Copyright (c) Daniel Leong

Permission to use, copy, modify, and/or distribute this software for any purpose with or without fee
is hereby granted, provided that the above copyright notice and this permission notice appear in all
copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH REGARD TO THIS SOFTWARE
INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE
FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS
OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING
OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
```

Note: the playactor repository does not ship a separate LICENSE file; the license is the one declared
in its `package.json`.

No code from pyremoteplay (GPL-3.0) or chiaki-ng (AGPL-3.0) is included; they were only read as references.
