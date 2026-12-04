"""The certificate authority apps need for the API's HTTPS port, as the gateway serves it (GET /v1/outcrop/ca.crt).
Standard library only.

The fingerprint is SHA-256 over the certificate's DER bytes, as colon-separated upper-case hex pairs: what browsers,
`openssl x509 -fingerprint -sha256` and `outcrop console ca` show, so a person can compare them.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

_PEM = re.compile(rb"-----BEGIN CERTIFICATE-----\s*([A-Za-z0-9+/=\s]+?)\s*-----END CERTIFICATE-----")


@dataclass(frozen=True)
class CA:
    pem: bytes              # one certificate, PEM
    sha256: str             # AB:CD:… over its DER


def fingerprint(der: bytes) -> str:
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def parse(data: bytes) -> CA | None:
    """The first certificate in PEM text, or None when there is none that decodes."""
    m = _PEM.search(data or b"")
    if not m:
        return None
    try:
        der = base64.b64decode(re.sub(rb"\s", b"", m.group(1)), validate=True)
    except (binascii.Error, ValueError):
        return None
    if not der:
        return None
    b64 = base64.b64encode(der)
    body = b"\n".join(b64[i:i + 64] for i in range(0, len(b64), 64))
    return CA(b"-----BEGIN CERTIFICATE-----\n" + body + b"\n-----END CERTIFICATE-----\n", fingerprint(der))


class CAFile:
    """A CA file read again only when it changes (its size and modification time)."""

    def __init__(self):
        self._seen: tuple | None = None
        self._ca: CA | None = None

    def get(self, path: Path | None) -> CA | None:
        if path is None:
            return None
        try:
            st = path.stat()
        except OSError:
            self._seen, self._ca = None, None
            return None
        key = (str(path), st.st_size, st.st_mtime_ns)
        if key != self._seen:
            try:
                self._ca = parse(path.read_bytes())
            except OSError:
                self._ca = None
            self._seen = key
        return self._ca
