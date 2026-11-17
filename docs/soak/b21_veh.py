# -*- coding: utf-8 -*-
"""B-21 原生栈探针：给当前 Python 进程装 VEH，access violation 时把
模块名 + 偏移的调用栈写到 b21-native-stack.log，然后交给 WER。

用法（在 pc 目录）：
  python ..\docs\soak\b21_veh.py -q tests\test_api_bridge.py ...
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "b21-native-stack.log")
_fd = os.open(LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)


def _log(text: str) -> None:
    os.write(_fd, (text + "\n").encode("utf-8", "replace"))


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll", use_last_error=True)


class EXCEPTION_RECORD(ctypes.Structure):
    _fields_ = [
        ("ExceptionCode", wintypes.DWORD),
        ("ExceptionFlags", wintypes.DWORD),
        ("ExceptionRecord", ctypes.c_void_p),
        ("ExceptionAddress", ctypes.c_void_p),
        ("NumberParameters", wintypes.DWORD),
        ("ExceptionInformation", ctypes.c_void_p * 15),
    ]


class EXCEPTION_POINTERS(ctypes.Structure):
    _fields_ = [
        ("ExceptionRecord", ctypes.POINTER(EXCEPTION_RECORD)),
        ("ContextRecord", ctypes.c_void_p),
    ]


kernel32.GetModuleHandleExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    ctypes.POINTER(wintypes.HMODULE),
]
kernel32.GetModuleHandleExW.restype = wintypes.BOOL
kernel32.GetModuleFileNameW.argtypes = [
    wintypes.HMODULE,
    wintypes.LPWSTR,
    wintypes.DWORD,
]
kernel32.GetModuleFileNameW.restype = wintypes.DWORD
ntdll.RtlCaptureStackBackTrace.argtypes = [
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(wintypes.DWORD),
]
ntdll.RtlCaptureStackBackTrace.restype = wintypes.USHORT

GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS = 0x00000004
GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT = 0x00000002


def _module_for(addr: int) -> tuple[str, int]:
    hmod = wintypes.HMODULE()
    ok = kernel32.GetModuleHandleExW(
        GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS
        | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
        wintypes.LPCWSTR(addr),
        ctypes.byref(hmod),
    )
    if not ok:
        return "<unknown>", addr
    buf = ctypes.create_unicode_buffer(32768)
    n = kernel32.GetModuleFileNameW(hmod, buf, len(buf))
    return (buf.value if n else "<unknown>"), addr - int(hmod.value)


def _handler(info_ptr):
    try:
        info = ctypes.cast(info_ptr, ctypes.POINTER(EXCEPTION_POINTERS)).contents
        rec = info.ExceptionRecord.contents
        code = int(rec.ExceptionCode)
        addr = int(rec.ExceptionAddress or 0)
        try:
            params = [int(rec.ExceptionInformation[i] or 0) for i in range(rec.NumberParameters)]
        except Exception:
            params = []
        mod, off = _module_for(addr)
        _log(f"NATIVE exception code=0x{code:08X} addr=0x{addr:X} module={mod}+0x{off:X} params={params}")
        if code == 0xC0000005:  # access violation only; don't spam on every C++ exception
            frames = (ctypes.c_void_p * 64)()
            count = ntdll.RtlCaptureStackBackTrace(0, len(frames), frames, None)
            for i in range(count):
                faddr = int(frames[i] or 0)
                fmod, foff = _module_for(faddr)
                _log(f"  #{i:02d} 0x{faddr:X} {fmod}+0x{foff:X}")
    except Exception as exc:  # never let the probe kill the process by itself
        try:
            _log(f"VEH probe error: {exc!r}")
        except Exception:
            pass
    return 0  # EXCEPTION_CONTINUE_SEARCH


_handler_c = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(_handler)
kernel32.AddVectoredExceptionHandler.argtypes = [wintypes.ULONG, ctypes.c_void_p]
kernel32.AddVectoredExceptionHandler.restype = ctypes.c_void_p
kernel32.AddVectoredExceptionHandler(1, _handler_c)
_log(f"=== VEH installed pid={os.getpid()} argv={sys.argv[1:]!r} ===")

import pytest  # noqa: E402

raise SystemExit(pytest.main(sys.argv[1:]))
