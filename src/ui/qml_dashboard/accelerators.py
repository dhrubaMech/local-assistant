"""GPU and NPU utilisation on Windows (Intel integrated graphics, Intel AI Boost NPU).

Reads the same "GPU Engine" performance counters Task Manager uses, through the
PDH API. Each adapter is a LUID; an adapter with a 3D engine is a GPU, an adapter
with only compute engines (no 3D) is an NPU. Utilisation of an adapter is the
busiest engine on it, summed across processes.
"""
import ctypes
import re
import subprocess
import sys
from ctypes import wintypes
from typing import Dict, Optional, Tuple

_PDH_MORE_DATA = 0x800007D2
_PDH_FMT_DOUBLE = 0x00000200
_COUNTER = r"\GPU Engine(*)\Utilization Percentage"
_NAME = re.compile(r"luid_(0x[0-9a-f]+_0x[0-9a-f]+)_phys_(\d+)_eng_(\d+)_engtype_(\w+)", re.IGNORECASE)
_NPU_PROBE = (
    "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
    "Where-Object { $_.FriendlyName -match 'NPU|AI Boost|Neural' } | "
    "Select-Object -First 1 -ExpandProperty FriendlyName"
)


class _Value(ctypes.Structure):
    _fields_ = [("CStatus", wintypes.DWORD), ("value", ctypes.c_double)]


class _Item(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("fmt", _Value)]


class AcceleratorMonitor:
    """sample() returns (gpu_percent, npu_percent); None means not available."""

    def __init__(self) -> None:
        self._pdh = None
        self._query = None
        self._counter = None
        self._npu_present: Optional[bool] = None
        if sys.platform == "win32":
            self._open()

    def _open(self) -> None:
        try:
            pdh = ctypes.WinDLL("pdh")
            pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
            pdh.PdhAddEnglishCounterW.argtypes = [
                ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)
            ]
            pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
            pdh.PdhGetFormattedCounterArrayW.argtypes = [
                ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
            ]
            for fn in (pdh.PdhOpenQueryW, pdh.PdhAddEnglishCounterW,
                       pdh.PdhCollectQueryData, pdh.PdhGetFormattedCounterArrayW):
                fn.restype = wintypes.DWORD

            query = ctypes.c_void_p()
            if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
                return
            counter = ctypes.c_void_p()
            if pdh.PdhAddEnglishCounterW(query, _COUNTER, 0, ctypes.byref(counter)) != 0:
                return
            pdh.PdhCollectQueryData(query)  # rate counters need a first sample
            self._pdh, self._query, self._counter = pdh, query, counter
        except (OSError, AttributeError):
            self._counter = None

    def _detect_npu(self) -> bool:
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", _NPU_PROBE],
                capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return bool(out.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            return False

    def _adapters(self) -> Dict[str, Tuple[bool, float]]:
        """luid -> (has a 3D engine, utilisation of its busiest engine)."""
        pdh = self._pdh
        if pdh.PdhCollectQueryData(self._query) != 0:
            return {}
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        status = pdh.PdhGetFormattedCounterArrayW(
            self._counter, _PDH_FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), None
        )
        if status != _PDH_MORE_DATA or size.value == 0:
            return {}
        buf = ctypes.create_string_buffer(size.value)
        status = pdh.PdhGetFormattedCounterArrayW(
            self._counter, _PDH_FMT_DOUBLE, ctypes.byref(size), ctypes.byref(count), buf
        )
        if status != 0:
            return {}

        items = ctypes.cast(buf, ctypes.POINTER(_Item))
        engines: Dict[str, Dict[str, float]] = {}
        has_3d: Dict[str, bool] = {}
        for i in range(count.value):
            item = items[i]
            if item.fmt.CStatus not in (0, 1):
                continue
            m = _NAME.search(item.name or "")
            if not m:
                continue
            luid = m.group(1).lower()
            engine = f"{m.group(2)}_{m.group(3)}"
            per_engine = engines.setdefault(luid, {})
            per_engine[engine] = per_engine.get(engine, 0.0) + item.fmt.value
            if m.group(4).lower().startswith("3d"):
                has_3d[luid] = True
        return {luid: (has_3d.get(luid, False), min(100.0, max(per.values()))) for luid, per in engines.items()}

    def sample(self) -> Tuple[Optional[float], Optional[float]]:
        if self._counter is None:
            return None, None
        if self._npu_present is None:
            self._npu_present = self._detect_npu()
        adapters = self._adapters()
        gpus = [load for is_gpu, load in adapters.values() if is_gpu]
        npus = [load for is_gpu, load in adapters.values() if not is_gpu]
        gpu = max(gpus) if gpus else None
        npu = max(npus) if npus else (0.0 if self._npu_present else None)
        return gpu, npu
