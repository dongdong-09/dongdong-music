"""低性能模式的兼容后端探针（Python 版 app.py 使用；Rust 主后端走原生 DXGI/Win32）。

返回结构与 rust-backend/src/performance.rs 的 /api/performance 对齐：
  - 显卡：已知核显厂商 + 小专用显存判为 integrated；独显存在时不自动判成核显电脑。
  - 全屏：枚举可见顶层窗口，确认无边框/独占全屏铺满所在显示器，排除本播放器的
    Python/Chrome 子进程与桌面外壳；不读取标题，不上报其他应用的名称。
硬件列表只探测一次；全屏检测无子进程、无 PowerShell 常驻轮询。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import threading
import time

IS_WINDOWS = os.name == 'nt'
_HW_CACHE = None
_HW_LOCK = threading.Lock()
_GIB = 1024 ** 3


def classify_adapter(name='', pnp='', ram=None):
    """按设备类型与显存分档；虚拟显示卡/Basic Render 不计入集成或独立显卡。"""
    n = str(name or '').lower()
    p = str(pnp or '').upper()
    r = int(ram or 0)
    if p.startswith('ROOT\\') or any(k in n for k in (
            'basic render', 'basic display', 'virtual', 'indirect display', 'remote display',
            'parsec', 'gameviewer', 'vmware', 'virtualbox', 'citrix', 'hyper-v')):
        return 'other'
    if 'VEN_10DE' in p or any(k in n for k in ('nvidia', 'geforce', 'quadro', 'rtx ')):
        return 'discrete'
    if 'VEN_8086' in p or 'intel' in n:
        return 'integrated' if 0 < r < _GIB else 'discrete'
    if 'VEN_1002' in p or 'VEN_1022' in p or 'amd' in n or 'radeon' in n:
        return 'integrated' if 0 < r <= _GIB else 'discrete'
    if 'VEN_5143' in p or 'qualcomm' in n or ' adreno' in n:
        return 'integrated'
    return 'other'


def _windows_hardware():
    """读取系统已经枚举好的显示控制器；PowerShell 只在这里启动一次并随即退出。"""
    script = (
        "$ProgressPreference='SilentlyContinue';"
        "$a=@(Get-CimInstance Win32_VideoController | Select-Object Name,PNPDeviceID,AdapterRAM);"
        "ConvertTo-Json -InputObject $a -Compress"
    )
    try:
        cp = subprocess.run(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden', '-Command', script],
            capture_output=True, timeout=12,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        text = cp.stdout.decode('utf-8-sig', errors='replace').strip()
        data = json.loads(text) if text else []
        if isinstance(data, dict):
            data = [data]
        adapters = []
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict):
                continue
            name = str(item.get('Name') or '').strip()
            if not name:
                continue
            pnp = str(item.get('PNPDeviceID') or '')
            ram = item.get('AdapterRAM')
            ram = int(ram) if isinstance(ram, (int, float)) and ram > 0 else 0
            kind = classify_adapter(name, pnp, ram)
            adapters.append({
                'name': name, 'vendor_id': pnp.split('\\')[0] if '\\' in pnp else '',
                'kind': kind, 'dedicated_memory_mb': round(ram / 1048576),
                'shared_memory_mb': 0,
            })
        has_integrated = any(a['kind'] == 'integrated' for a in adapters)
        has_discrete = any(a['kind'] == 'discrete' for a in adapters)
        return adapters, has_integrated, has_discrete, has_integrated and not has_discrete
    except Exception:
        return [], False, False, False


def hardware():
    global _HW_CACHE
    if _HW_CACHE is not None:
        return _HW_CACHE
    with _HW_LOCK:
        if _HW_CACHE is None:
            if IS_WINDOWS:
                adapters, hi, hd, only = _windows_hardware()
            else:
                adapters, hi, hd, only = [], False, False, False
            _HW_CACHE = (adapters, hi, hd, only)
        return _HW_CACHE


if IS_WINDOWS:
    class MONITORINFO(ctypes.Structure):
        _fields_ = [('cbSize', wt.DWORD), ('rcMonitor', wt.RECT),
                    ('rcWork', wt.RECT), ('dwFlags', wt.DWORD)]

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [('dwSize', wt.DWORD), ('cntUsage', wt.DWORD),
                    ('th32ProcessID', wt.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
                    ('th32ModuleID', wt.DWORD), ('cntThreads', wt.DWORD),
                    ('th32ParentProcessID', wt.DWORD), ('pcPriClassBase', wt.LONG),
                    ('dwFlags', wt.DWORD), ('szExeFile', ctypes.c_wchar * 260)]

    _user32 = ctypes.WinDLL('user32', use_last_error=True)
    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    try:
        _dwmapi = ctypes.WinDLL('dwmapi')
    except OSError:
        _dwmapi = None

    _WNDPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    _user32.IsWindowVisible.argtypes = [wt.HWND]
    _user32.IsWindowVisible.restype = wt.BOOL
    _user32.IsIconic.argtypes = [wt.HWND]
    _user32.IsIconic.restype = wt.BOOL
    _user32.IsZoomed.argtypes = [wt.HWND]
    _user32.IsZoomed.restype = wt.BOOL
    _user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wt.DWORD
    _user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    _user32.GetWindowRect.restype = wt.BOOL
    _user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    _user32.MonitorFromWindow.restype = wt.HANDLE
    _user32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(MONITORINFO)]
    _user32.GetMonitorInfoW.restype = wt.BOOL
    _user32.EnumWindows.argtypes = [_WNDPROC, wt.LPARAM]
    _user32.EnumWindows.restype = wt.BOOL
    _kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    _kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _kernel32.Process32FirstW.restype = wt.BOOL
    _kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _kernel32.Process32NextW.restype = wt.BOOL
    _kernel32.CloseHandle.argtypes = [wt.HANDLE]
    _kernel32.CloseHandle.restype = wt.BOOL
    if _dwmapi is not None:
        _dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
        _dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    _SHELL_EXES = {'explorer.exe', 'lockapp.exe', 'shellexperiencehost.exe',
                   'startmenuexperiencehost.exe', 'searchhost.exe', 'searchapp.exe'}
    _WS_CHILD, _WS_THICKFRAME, _WS_CAPTION, _WS_MAXIMIZE = 0x40000000, 0x00040000, 0x00C00000, 0x01000000
    # WS_EX_LAYERED / TRANSPARENT / TOOLWINDOW / NOACTIVATE：NVIDIA 等透明覆盖层的特征。
    _OVERLAY_EXSTYLE = 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000

    def _process_tree():
        parents, shells = {}, set()
        handle = _kernel32.CreateToolhelp32Snapshot(0x2, 0)
        if not handle or handle == ctypes.c_void_p(-1).value:
            return parents, shells
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = _kernel32.Process32FirstW(handle, ctypes.byref(entry))
            while ok and len(parents) < 16384:
                parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                if entry.szExeFile.lower() in _SHELL_EXES:
                    shells.add(int(entry.th32ProcessID))
                ok = _kernel32.Process32NextW(handle, ctypes.byref(entry))
        finally:
            _kernel32.CloseHandle(handle)
        return parents, shells

    def _belongs_to_us(pid, parents):
        own = os.getpid()
        seen = set()
        for _ in range(64):
            if pid == own:
                return True
            if not pid or pid in seen:
                return False
            seen.add(pid)
            pid = parents.get(pid, 0)
        return False

    def _fullscreen_geometry(style, zoomed, window, monitor):
        bordered = bool(style & (_WS_CAPTION | _WS_THICKFRAME))
        maximized = bool(zoomed or (style & _WS_MAXIMIZE))
        # 带标题栏/粗边框的普通最大化不算全屏；无边框最大化、F11、独占全屏才计。
        if bordered and maximized:
            return False
        if monitor.right - monitor.left < 320 or monitor.bottom - monitor.top < 240:
            return False
        return (window.left <= monitor.left + 2 and window.top <= monitor.top + 2
                and window.right >= monitor.right - 2 and window.bottom >= monitor.bottom - 2)

    def other_fullscreen():
        parents, shells = _process_tree()
        found = [False]

        def visit(hwnd, _lparam):
            try:
                if not hwnd or found[0]:
                    return True
                if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
                    return True
                pid = wt.DWORD(0)
                _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                pid = int(pid.value)
                if not pid or pid in shells or _belongs_to_us(pid, parents):
                    return True
                style = int(_user32.GetWindowLongPtrW(hwnd, -16)) & 0xFFFFFFFF
                if style & _WS_CHILD:
                    return True
                if int(_user32.GetWindowLongPtrW(hwnd, -20)) & _OVERLAY_EXSTYLE:
                    return True
                rect = wt.RECT()
                if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return True
                monitor_handle = _user32.MonitorFromWindow(hwnd, 2)
                if not monitor_handle:
                    return True
                info = MONITORINFO()
                info.cbSize = ctypes.sizeof(MONITORINFO)
                if not _user32.GetMonitorInfoW(monitor_handle, ctypes.byref(info)):
                    return True
                if not _fullscreen_geometry(style, bool(_user32.IsZoomed(hwnd)), rect, info.rcMonitor):
                    return True
                if _dwmapi is not None:
                    cloaked = wt.DWORD(0)
                    hr = _dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
                    if hr >= 0 and cloaked.value:
                        return True
                found[0] = True
                return False
            except Exception:
                return True

        callback = _WNDPROC(visit)
        try:
            _user32.EnumWindows(callback, 0)
        except Exception:
            pass
        return found[0]
else:
    def other_fullscreen():
        return False


def status():
    adapters, hi, hd, only = hardware()
    return {
        'ok': True, 'supported': IS_WINDOWS,
        'integrated_only': only, 'has_integrated': hi, 'has_discrete': hd,
        'adapters': adapters, 'other_fullscreen': other_fullscreen() if IS_WINDOWS else False,
        'source': 'cim+win32' if IS_WINDOWS else 'unavailable',
    }
