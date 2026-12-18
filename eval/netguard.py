"""'Network off' for evaluation: block every non-loopback socket connection inside this process.

Loopback stays allowed (local Ollama on 127.0.0.1). Hugging Face is forced offline (cached models only), Bhashini
and map tiles become unreachable — exactly the demo-with-no-internet scenario of §3.7 / §9.
"""
from __future__ import annotations

import contextlib
import ipaddress
import os
import socket

_orig_connect = socket.socket.connect
_orig_create = socket.create_connection
_orig_getaddrinfo = socket.getaddrinfo


def _is_loopback(host) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host in ("localhost",)


def _connect(self, address):
    host = address[0] if isinstance(address, tuple) else address
    if not _is_loopback(host):
        raise OSError(f"network disabled by eval.netguard (blocked {host})")
    return _orig_connect(self, address)


def _getaddrinfo(host, *a, **k):
    if host is not None and not _is_loopback(host):
        raise socket.gaierror(f"network disabled by eval.netguard (dns {host})")
    return _orig_getaddrinfo(host, *a, **k)


@contextlib.contextmanager
def network_off():
    env = {k: os.environ.get(k) for k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")}
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    socket.socket.connect = _connect
    socket.getaddrinfo = _getaddrinfo
    try:
        yield
    finally:
        socket.socket.connect = _orig_connect
        socket.getaddrinfo = _orig_getaddrinfo
        for k, v in env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def check_blocked() -> bool:
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=2)
        return False
    except OSError:
        return True
