"""Métricas locais de processos iniciados pela central."""
import ctypes as C
from ctypes import wintypes as W
import json
import os
import re
import subprocess
from functools import lru_cache


class MemoryCounters(C.Structure):
    _fields_ = [('cb', W.DWORD), ('PageFaultCount', W.DWORD)] + [
        (name, C.c_size_t) for name in (
            'PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
            'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage',
            'PagefileUsage', 'PeakPagefileUsage', 'PrivateUsage')]


@lru_cache(maxsize=1)
def _process_api():
    kernel = C.WinDLL('kernel32', use_last_error=True)
    psapi = C.WinDLL('psapi', use_last_error=True)
    kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel.OpenProcess.restype = W.HANDLE
    kernel.CloseHandle.argtypes = [W.HANDLE]
    kernel.GetProcessTimes.argtypes = [W.HANDLE] + [C.POINTER(W.FILETIME)] * 4
    psapi.GetProcessMemoryInfo.argtypes = [W.HANDLE, C.POINTER(MemoryCounters), W.DWORD]
    return kernel, psapi


def process_sample(pid):
    if os.name != 'nt': return None
    kernel, psapi = _process_api()
    handle = kernel.OpenProcess(0x1000 | 0x0010, False, int(pid))
    if not handle: return None
    try:
        times = [W.FILETIME() for _ in range(4)]
        memory = MemoryCounters(); memory.cb = C.sizeof(memory)
        if not kernel.GetProcessTimes(handle, *(C.byref(t) for t in times)): return None
        if not psapi.GetProcessMemoryInfo(handle, C.byref(memory), memory.cb): return None
        ticks = lambda t: (t.dwHighDateTime << 32) | t.dwLowDateTime
        return dict(cpu_seconds=(ticks(times[2]) + ticks(times[3])) / 10_000_000,
                    private_bytes=memory.PrivateUsage, working_bytes=memory.WorkingSetSize,
                    created=ticks(times[0]))
    finally:
        kernel.CloseHandle(handle)


def gpu_3d_samples():
    """Consulta opcional ao contador do Windows. Retorna o maior motor 3D por PID."""
    command = ("$ErrorActionPreference='Stop'; "
               "Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine | "
               "Where-Object {$_.Name -match 'engtype_3D($|_)'} | "
               "Select-Object Name,UtilizationPercentage | ConvertTo-Json -Compress")
    try:
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                                capture_output=True, timeout=12, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode: return None
        rows = json.loads(result.stdout.decode('utf-8-sig') or '[]')
        if isinstance(rows, dict): rows = [rows]
        if not rows: return None
        values = {}
        for row in rows:
            match = re.search(r'pid_(\d+)_', row.get('Name', ''))
            if match:
                pid = int(match.group(1))
                values[pid] = max(values.get(pid, 0), float(row.get('UtilizationPercentage', 0)))
        return values
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return None
