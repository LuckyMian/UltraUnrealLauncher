"""标准库实现的 Windows 网卡收发速率采样。"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes


_IPHLPAPI = None


def _uint32_delta(current: int, previous: int) -> int:
    """计算 32 位无符号计数器差值，支持计数器回绕。"""
    return (int(current) - int(previous)) & 0xFFFFFFFF


class NetworkSpeedMonitor:
    """按网卡索引维护快照并返回累计下载/上传字节速率。"""

    def __init__(self) -> None:
        self._previous: dict[int, tuple[int, int]] = {}
        self._last_time: float | None = None

    def sample(self) -> tuple[float, float]:
        """采样活跃物理网卡，返回下载和上传字节/秒。"""
        if sys.platform != "win32":
            return 0.0, 0.0
        now = time.monotonic()
        rows = self._read_active_adapters()
        down = 0
        up = 0
        current: dict[int, tuple[int, int]] = {}
        for index, in_octets, out_octets in rows:
            current[index] = (in_octets, out_octets)
            previous = self._previous.get(index)
            if previous is not None:
                down += _uint32_delta(in_octets, previous[0])
                up += _uint32_delta(out_octets, previous[1])
        prev_time = self._last_time
        self._previous = current
        self._last_time = now
        if prev_time is None:
            return 0.0, 0.0
        elapsed = max(now - prev_time, 1e-3)
        return float(down) / elapsed, float(up) / elapsed

    def _read_active_adapters(self) -> list[tuple[int, int, int]]:
        if sys.platform != "win32":
            return []
        try:
            iphlpapi = _load_iphlpapi()
            size = wintypes.ULONG(0)
            result = iphlpapi.GetIfTable(None, ctypes.byref(size), False)
            if result != 0 and size.value <= 0:
                return []
            buffer = ctypes.create_string_buffer(size.value)
            result = iphlpapi.GetIfTable(buffer, ctypes.byref(size), False)
            if result != 0:
                return []
            table = ctypes.cast(buffer, ctypes.POINTER(_MIB_IFTABLE)).contents
            rows: list[tuple[int, int, int]] = []
            row_ptr = ctypes.cast(ctypes.addressof(table.table), ctypes.POINTER(_MIB_IFROW))
            for offset in range(int(table.dwNumEntries)):
                row = row_ptr[offset]
                if row.dwType == 24 or row.dwPhysAddrLen <= 0 or row.dwOperStatus < 4:
                    continue
                rows.append((int(row.dwIndex), int(row.dwInOctets), int(row.dwOutOctets)))
            return rows
        except (AttributeError, OSError, ctypes.ArgumentError, ValueError):
            return []


def _load_iphlpapi():
    global _IPHLPAPI
    if _IPHLPAPI is None:
        _IPHLPAPI = ctypes.windll.iphlpapi
        _IPHLPAPI.GetIfTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG), wintypes.BOOL]
        _IPHLPAPI.GetIfTable.restype = wintypes.DWORD
    return _IPHLPAPI


class _MIB_IFROW(ctypes.Structure):
    _fields_ = [
        ("wszName", wintypes.WCHAR * 256),
        ("dwIndex", wintypes.DWORD),
        ("dwType", wintypes.DWORD),
        ("dwMtu", wintypes.DWORD),
        ("dwSpeed", wintypes.DWORD),
        ("dwPhysAddrLen", wintypes.DWORD),
        ("bPhysAddr", ctypes.c_ubyte * 8),
        ("dwAdminStatus", wintypes.DWORD),
        ("dwOperStatus", wintypes.DWORD),
        ("dwLastChange", wintypes.DWORD),
        ("dwInOctets", wintypes.DWORD),
        ("dwInUcastPkts", wintypes.DWORD),
        ("dwInNUcastPkts", wintypes.DWORD),
        ("dwInDiscards", wintypes.DWORD),
        ("dwInErrors", wintypes.DWORD),
        ("dwInUnknownProtos", wintypes.DWORD),
        ("dwOutOctets", wintypes.DWORD),
        ("dwOutUcastPkts", wintypes.DWORD),
        ("dwOutNUcastPkts", wintypes.DWORD),
        ("dwOutDiscards", wintypes.DWORD),
        ("dwOutErrors", wintypes.DWORD),
        ("dwOutQLen", wintypes.DWORD),
        ("dwDescrLen", wintypes.DWORD),
        ("bDescr", ctypes.c_ubyte * 256),
    ]


class _MIB_IFTABLE(ctypes.Structure):
    _fields_ = [
        ("dwNumEntries", wintypes.DWORD),
        ("table", _MIB_IFROW * 1),
    ]


def format_speed(bps: float) -> str:
    """将字节/秒格式化为紧凑的网络速率文本。"""
    value = max(0.0, float(bps))
    units = ("B/s", "KB/s", "MB/s", "GB/s", "TB/s")
    unit_index = 0
    while value >= 1024.0 and unit_index < len(units) - 1:
        value /= 1024.0
        unit_index += 1
    if unit_index == 0:
        return f"{int(value)} {units[unit_index]}"
    return f"{value:.1f} {units[unit_index]}"
