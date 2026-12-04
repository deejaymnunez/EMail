"""Passwords and sign-in tokens.

They are kept in one file encrypted with Windows' own data protection (DPAPI), so only the
same Windows user on the same PC can read them. Nothing is ever written in plain text on
Windows. On other systems (used only for testing) the file is plain JSON.
"""

import ctypes
import json
import os
import sys
import threading

from .paths import secrets_path

_lock = threading.Lock()
_cache = None


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _protect(data: bytes, encrypt: bool) -> bytes:
    if sys.platform != "win32":
        return data
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _Blob()
    entropy_bytes = b"EMail-secrets-v1"
    ebuf = ctypes.create_string_buffer(entropy_bytes, len(entropy_bytes))
    entropy = _Blob(len(entropy_bytes), ctypes.cast(ebuf, ctypes.POINTER(ctypes.c_char)))
    fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(blob_in), None, ctypes.byref(entropy), None, None, 0x01, ctypes.byref(blob_out))
    if not ok:
        raise OSError("Windows could not protect or read the saved sign-in data.")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _load():
    global _cache
    if _cache is not None:
        return _cache
    path = secrets_path()
    if os.path.exists(path):
        try:
            with open(path, "rb") as f:
                _cache = json.loads(_protect(f.read(), encrypt=False).decode("utf-8"))
        except Exception:
            _cache = {}
    else:
        _cache = {}
    return _cache


def _save():
    path = secrets_path()
    raw = json.dumps(_cache).encode("utf-8")
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(_protect(raw, encrypt=True))
    os.replace(tmp, path)


def get(key, default=None):
    with _lock:
        return _load().get(key, default)


def put(key, value):
    with _lock:
        _load()[key] = value
        _save()


def delete(key):
    with _lock:
        data = _load()
        for k in [k for k in data if k == key or k.startswith(key + ":")]:
            del data[k]
        _save()
