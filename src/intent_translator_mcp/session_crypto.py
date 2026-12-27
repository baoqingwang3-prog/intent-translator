"""Seal short-lived hook prompts with the local OS account secret.

A pre-action hook runs in a different process from the prompt event, so the latest
user wording has to survive across processes. Writing it as plaintext into SQLite
leaves readable request text on disk for the whole session TTL, which conflicts
with the profile invariant `shadow_evaluation.store_full_utterance = false`.

On Windows the bytes are sealed with DPAPI (CryptProtectData) to the current user
account, so another account or a copied database cannot read them. On POSIX there
is no portable OS secret store in the standard library; callers see the
`plaintext-posix` scheme and must keep the database at mode 0600.
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

DPAPI_USER = "dpapi-user"
PLAINTEXT_POSIX = "plaintext-posix"


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _as_blob(data: bytes) -> tuple[_DataBlob, object]:
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _crypt32():
    library = ctypes.WinDLL("crypt32.dll", use_last_error=True)
    library.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    library.CryptProtectData.restype = wintypes.BOOL
    library.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    library.CryptUnprotectData.restype = wintypes.BOOL
    return library


def _free_blob(blob: _DataBlob) -> None:
    if not blob.pbData:
        return
    kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))


def _transform(data: bytes, *, protect: bool) -> bytes:
    source, keepalive = _as_blob(data)
    output = _DataBlob()
    library = _crypt32()
    call = library.CryptProtectData if protect else library.CryptUnprotectData
    ok = call(
        ctypes.byref(source), None, None, None, None, 0, ctypes.byref(output)
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI transform failed")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        _free_blob(output)
        del keepalive


def seal(text: str) -> tuple[bytes, str]:
    """Return (stored bytes, scheme). Never returns the request text itself."""
    if os.name != "nt":
        return text.encode("utf-8"), PLAINTEXT_POSIX
    return _transform(text.encode("utf-8"), protect=True), DPAPI_USER


def open_sealed(blob: bytes, scheme: str) -> str:
    """Restore the wording, or raise when the blob cannot be unsealed."""
    data = bytes(blob)
    if scheme == DPAPI_USER:
        return _transform(data, protect=False).decode("utf-8")
    return data.decode("utf-8")
