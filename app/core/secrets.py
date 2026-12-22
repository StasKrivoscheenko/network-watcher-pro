"""Encrypt secrets at rest with Windows DPAPI (bound to the current user account)."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes

_PREFIX = "dpapi:"
_UI_FORBIDDEN = 0x1


class SecretError(Exception):
    """The secret could not be protected or recovered."""


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.LocalFree.argtypes = [ctypes.c_void_p]
_kernel32.LocalFree.restype = ctypes.c_void_p
for _fn in (_crypt32.CryptProtectData, _crypt32.CryptUnprotectData):
    _fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    _fn.restype = wintypes.BOOL


def _call(function, data: bytes) -> bytes:
    buffer = ctypes.create_string_buffer(data, len(data))
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    result = _Blob()
    if not function(ctypes.byref(source), None, None, None, None, _UI_FORBIDDEN, ctypes.byref(result)):
        raise SecretError(f"Windows data protection failed (error {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        _kernel32.LocalFree(result.data)


def protect(plain: str) -> str:
    if not plain:
        return ""
    return _PREFIX + base64.b64encode(_call(_crypt32.CryptProtectData, plain.encode())).decode()


def unprotect(stored: str) -> str:
    if not stored:
        return ""
    if not stored.startswith(_PREFIX):
        raise SecretError("Stored secret is not in the protected format")
    return _call(_crypt32.CryptUnprotectData, base64.b64decode(stored[len(_PREFIX):])).decode()
