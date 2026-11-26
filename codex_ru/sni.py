"""Разбор ClientHello: достаем SNI, чтобы понять, к какому хосту идет коннект.

TLS не терминируем — байты идут насквозь, сертификат настоящий.
"""

from __future__ import annotations

HANDSHAKE = 0x16
CLIENT_HELLO = 0x01
EXT_SERVER_NAME = 0x0000


def tls_record_end(buf: bytes) -> int | None:
    """Длина первого TLS-записи или None, если заголовка еще нет."""
    if len(buf) < 5:
        return None
    if buf[0] != HANDSHAKE:
        return -1
    return 5 + int.from_bytes(buf[3:5], "big")


def extract_sni(buf: bytes) -> str | None:
    try:
        return _extract(buf)
    except (IndexError, ValueError, UnicodeDecodeError):
        return None


def _extract(buf: bytes) -> str | None:
    end = tls_record_end(buf)
    if end is None or end < 0 or len(buf) < end:
        return None

    hs = buf[5:end]
    if len(hs) < 4 or hs[0] != CLIENT_HELLO:
        return None

    i = 4
    i += 2  # legacy_version
    i += 32  # random

    sid_len = hs[i]
    i += 1 + sid_len

    cs_len = int.from_bytes(hs[i : i + 2], "big")
    i += 2 + cs_len

    comp_len = hs[i]
    i += 1 + comp_len

    ext_total = int.from_bytes(hs[i : i + 2], "big")
    i += 2
    ext_end = min(len(hs), i + ext_total)

    while i + 4 <= ext_end:
        etype = int.from_bytes(hs[i : i + 2], "big")
        elen = int.from_bytes(hs[i + 2 : i + 4], "big")
        body = hs[i + 4 : i + 4 + elen]
        i += 4 + elen
        if etype != EXT_SERVER_NAME or len(body) < 2:
            continue
        j = 2
        while j + 3 <= len(body):
            ntype = body[j]
            nlen = int.from_bytes(body[j + 1 : j + 3], "big")
            name = body[j + 3 : j + 3 + nlen]
            if ntype == 0x00 and name:
                return name.decode("idna").rstrip(".")
            j += 3 + nlen
    return None
