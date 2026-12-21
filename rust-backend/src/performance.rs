//! 低性能模式的系统探针。
//!
//! Windows 下直接调用 DXGI 枚举真实显示适配器，并用顶层窗口几何/样式识别
//! “另一个应用全屏运行”。不启动 PowerShell、不弹控制台、不读取窗口标题。
//! 显卡只在首次请求时枚举一次；全屏状态由前端在页面可见时低频轮询。

use crate::http_util::json_with;
use axum::http::StatusCode;
use axum::response::Response;
use serde_json::{Value, json};

#[cfg(windows)]
mod windows_probe {
    use serde::Serialize;
    use std::collections::{HashMap, HashSet};
    use std::ffi::c_void;
    use std::mem::{MaybeUninit, size_of};
    use std::sync::OnceLock;
    use windows_sys::Win32::Foundation::{CloseHandle, HWND, INVALID_HANDLE_VALUE, LPARAM, RECT};
    use windows_sys::Win32::Graphics::Dwm::{DWMWA_CLOAKED, DwmGetWindowAttribute};
    use windows_sys::Win32::Graphics::Gdi::{
        GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromWindow,
    };
    use windows_sys::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW,
        TH32CS_SNAPPROCESS,
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GWL_EXSTYLE, GWL_STYLE, GetWindowLongPtrW, GetWindowRect,
        GetWindowThreadProcessId, IsIconic, IsWindowVisible, IsZoomed, WS_CAPTION, WS_CHILD,
        WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TRANSPARENT, WS_MAXIMIZE,
        WS_THICKFRAME,
    };
    use windows_sys::core::{GUID, HRESULT};

    #[derive(Clone, Serialize)]
    pub struct Adapter {
        pub name: String,
        pub vendor_id: String,
        pub kind: &'static str,
        pub dedicated_memory_mb: u64,
        pub shared_memory_mb: u64,
    }

    #[derive(Clone)]
    pub struct Hardware {
        pub adapters: Vec<Adapter>,
        pub has_integrated: bool,
        pub has_discrete: bool,
        pub integrated_only: bool,
        pub error: Option<String>,
    }

    // IDXGI_ADAPTER_DESC1（dxgi.h）。这里只声明 ABI，接口仍由系统 dxgi.dll 提供。
    #[repr(C)]
    struct AdapterDesc1 {
        description: [u16; 128],
        vendor_id: u32,
        device_id: u32,
        subsys_id: u32,
        revision: u32,
        dedicated_video_memory: usize,
        dedicated_system_memory: usize,
        shared_system_memory: usize,
        adapter_luid_low: u32,
        adapter_luid_high: i32,
        flags: u32,
    }

    const IID_IDXGIFACTORY1: GUID = GUID::from_u128(0x770aae78_f26f_4dba_a829_253c83d1b387);
    const DXGI_ERROR_NOT_FOUND: HRESULT = 0x887A0002u32 as i32;
    const DXGI_ADAPTER_FLAG_SOFTWARE: u32 = 2;
    const GIB: u64 = 1024 * 1024 * 1024;
    const MIB: usize = 1024 * 1024;

    windows_link::link!("dxgi.dll" "system" fn CreateDXGIFactory1(riid: *const GUID, factory: *mut *mut c_void) -> HRESULT);

    type ReleaseFn = unsafe extern "system" fn(*mut c_void) -> u32;
    type EnumAdapters1Fn = unsafe extern "system" fn(*mut c_void, u32, *mut *mut c_void) -> HRESULT;
    type GetDesc1Fn = unsafe extern "system" fn(*mut c_void, *mut AdapterDesc1) -> HRESULT;

    /// 从 COM 对象的虚表取指定槽位的函数指针。只用于本文件声明的 DXGI 只读接口。
    unsafe fn vtable_fn<T: Copy>(this: *mut c_void, slot: usize) -> T {
        unsafe {
            let table = *(this as *mut *const *const c_void);
            let slot_ptr = table.add(slot);
            std::mem::transmute_copy::<*const c_void, T>(&*slot_ptr)
        }
    }

    fn utf16z(raw: &[u16]) -> String {
        let len = raw.iter().position(|&c| c == 0).unwrap_or(raw.len());
        String::from_utf16_lossy(&raw[..len])
    }

    /// 只看硬件架构粗略分档，不把品牌名当判据：
    /// - Intel 核显的专用显存通常 128–512 MB；Arc 独显有 GB 级专用显存。
    /// - AMD APU 通常只有 128–512 MB 专用、较大共享内存；独显有独立大显存。
    /// - 软件渲染器（Microsoft Basic Render 等）永远不算集成显卡。
    /// 未知设备（远程/虚拟显示适配器、采集卡）不参与自动判定，避免把虚拟显示误当核显。
    /// 返回 (kind, dedicated_bytes)，方便做单元测试。
    pub fn classify_adapter(
        vendor: u32,
        dedicated: u64,
        shared: u64,
        flags: u32,
    ) -> (&'static str, u64) {
        if flags & DXGI_ADAPTER_FLAG_SOFTWARE != 0 {
            return ("software", dedicated);
        }
        match vendor {
            0x8086 => {
                if dedicated < GIB {
                    ("integrated", dedicated)
                } else {
                    ("discrete", dedicated)
                }
            }
            0x10DE => ("discrete", dedicated),
            0x1002 | 0x1022 => {
                if dedicated <= GIB && shared > dedicated {
                    ("integrated", dedicated)
                } else {
                    ("discrete", dedicated)
                }
            }
            0x5143 | 0x13b5 | 0x1010 => {
                if dedicated < GIB {
                    ("integrated", dedicated)
                } else {
                    ("discrete", dedicated)
                }
            }
            _ => ("other", dedicated),
        }
    }

    fn dxgi_adapters() -> Result<Vec<Adapter>, String> {
        let mut factory: *mut c_void = std::ptr::null_mut();
        let hr = unsafe { CreateDXGIFactory1(&IID_IDXGIFACTORY1, &mut factory) };
        if hr < 0 || factory.is_null() {
            return Err(format!("DXGI 初始化失败 (0x{:08X})", hr as u32));
        }
        // SAFETY: factory 是本函数持有的有效 IDXGIFactory1 引用；虚表槽位对应
        // Release=2、IDXGIFactory1::EnumAdapters1=12；adapter 的 Release=2、GetDesc1=10。
        let result = unsafe {
            let release: ReleaseFn = vtable_fn(factory, 2);
            let enumerate: EnumAdapters1Fn = vtable_fn(factory, 12);
            let mut adapters = Vec::new();
            let mut error = None;
            for index in 0..32u32 {
                let mut raw: *mut c_void = std::ptr::null_mut();
                let hr = enumerate(factory, index, &mut raw);
                if hr == DXGI_ERROR_NOT_FOUND {
                    break;
                }
                if hr < 0 || raw.is_null() {
                    error = Some(format!("枚举显示适配器失败 (0x{:08X})", hr as u32));
                    break;
                }
                let get_desc: GetDesc1Fn = vtable_fn(raw, 10);
                let mut desc = MaybeUninit::<AdapterDesc1>::zeroed();
                let desc_hr = get_desc(raw, desc.as_mut_ptr());
                release(raw);
                if desc_hr < 0 {
                    error = Some(format!("读取显示适配器信息失败 (0x{:08X})", desc_hr as u32));
                    continue;
                }
                let desc = desc.assume_init();
                let dedicated = desc.dedicated_video_memory as u64;
                let shared = desc.shared_system_memory as u64;
                let (kind, _) = classify_adapter(desc.vendor_id, dedicated, shared, desc.flags);
                adapters.push(Adapter {
                    name: utf16z(&desc.description),
                    vendor_id: format!("0x{:04X}", desc.vendor_id),
                    kind,
                    dedicated_memory_mb: (dedicated / MIB as u64).max(0),
                    shared_memory_mb: (shared / MIB as u64).max(0),
                });
            }
            release(factory);
            match error {
                Some(err) => Err(err),
                None if adapters.is_empty() => Err("没有枚举到显示适配器".into()),
                None => Ok(adapters),
            }
        };
        result
    }

    pub fn hardware() -> Hardware {
        static CACHE: OnceLock<Hardware> = OnceLock::new();
        CACHE
            .get_or_init(|| {
                let (mut adapters, error) = match dxgi_adapters() {
                    Ok(list) => (list, None),
                    Err(err) => (Vec::new(), Some(err)),
                };
                // 某些混合显卡驱动把同一块独显重复枚举；API 展示时按名称/厂商/显存去重。
                let mut seen = HashSet::new();
                adapters.retain(|a| {
                    seen.insert((a.name.clone(), a.vendor_id.clone(), a.dedicated_memory_mb))
                });
                let has_integrated = adapters.iter().any(|a| a.kind == "integrated");
                let has_discrete = adapters.iter().any(|a| a.kind == "discrete");
                Hardware {
                    adapters,
                    has_integrated,
                    has_discrete,
                    // 混合显卡笔记本有独显，不算“集成显卡电脑”；只有核显时才自动触发。
                    integrated_only: has_integrated && !has_discrete,
                    error,
                }
            })
            .clone()
    }

    struct Snapshot(windows_sys::Win32::Foundation::HANDLE);
    impl Drop for Snapshot {
        fn drop(&mut self) {
            unsafe { CloseHandle(self.0) };
        }
    }

    struct ProcessTree {
        parents: HashMap<u32, u32>,
        shell_pids: HashSet<u32>,
    }

    fn process_tree() -> ProcessTree {
        let mut tree = ProcessTree {
            parents: HashMap::new(),
            shell_pids: HashSet::new(),
        };
        // SAFETY: 快照句柄由 Snapshot 关闭；PROCESSENTRY32W 按文档先写 dwSize。
        unsafe {
            let raw = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
            if raw == INVALID_HANDLE_VALUE || raw.is_null() {
                return tree;
            }
            let _guard = Snapshot(raw);
            let mut entry = MaybeUninit::<PROCESSENTRY32W>::zeroed();
            (*entry.as_mut_ptr()).dwSize = size_of::<PROCESSENTRY32W>() as u32;
            if Process32FirstW(raw, entry.as_mut_ptr()) != 0 {
                loop {
                    let e = entry.assume_init_ref();
                    tree.parents.insert(e.th32ProcessID, e.th32ParentProcessID);
                    let exe = utf16z(&e.szExeFile).to_ascii_lowercase();
                    // 桌面、锁屏、开始菜单等系统外壳即使在切换瞬间铺满屏幕，也不是
                    // “用户的其他应用”。UWP 宿主 ApplicationFrameHost 不在此列。
                    if matches!(
                        exe.as_str(),
                        "explorer.exe"
                            | "lockapp.exe"
                            | "shellexperiencehost.exe"
                            | "startmenuexperiencehost.exe"
                            | "searchhost.exe"
                            | "searchapp.exe"
                    ) {
                        tree.shell_pids.insert(e.th32ProcessID);
                    }
                    entry = MaybeUninit::<PROCESSENTRY32W>::zeroed();
                    (*entry.as_mut_ptr()).dwSize = size_of::<PROCESSENTRY32W>() as u32;
                    if Process32NextW(raw, entry.as_mut_ptr()) == 0 {
                        break;
                    }
                    if tree.parents.len() > 16384 {
                        break;
                    }
                }
            }
        }
        tree
    }

    fn belongs_to_us(mut pid: u32, parents: &HashMap<u32, u32>, own_pid: u32) -> bool {
        for _ in 0..64 {
            if pid == own_pid {
                return true;
            }
            if pid == 0 {
                return false;
            }
            let Some(&parent) = parents.get(&pid) else {
                return false;
            };
            if parent == pid {
                return false;
            }
            pid = parent;
        }
        false
    }

    /// 普通“最大化”有标题栏/粗边框且 IsZoomed=true，不算全屏。
    /// 无边框全屏/独占全屏通常是无边框弹出窗，窗口矩形覆盖所在显示器整个 rcMonitor。
    fn is_fullscreen_geometry(style: u32, zoomed: bool, window: &RECT, monitor: &RECT) -> bool {
        let framed = style & (WS_CAPTION | WS_THICKFRAME) != 0;
        let maximized = zoomed || (style & WS_MAXIMIZE) != 0;
        if maximized && framed {
            return false;
        }
        let mw = (monitor.right - monitor.left) as i64;
        let mh = (monitor.bottom - monitor.top) as i64;
        if mw < 320 || mh < 240 {
            return false;
        }
        let tolerance = 2i64;
        (window.left as i64) <= monitor.left as i64 + tolerance
            && (window.top as i64) <= monitor.top as i64 + tolerance
            && (window.right as i64) >= monitor.right as i64 - tolerance
            && (window.bottom as i64) >= monitor.bottom as i64 - tolerance
    }

    /// 透明悬浮层（NVIDIA/录屏/辅助瞄准覆盖层）也会铺满屏幕，但它们是覆盖工具，
    /// 不是用户正在全屏使用的应用。分层、点击穿透、无激活、工具窗均不计入。
    fn is_transparent_overlay(ex_style: u32) -> bool {
        ex_style & (WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) != 0
    }

    struct FullscreenProbe {
        parents: HashMap<u32, u32>,
        shell_pids: HashSet<u32>,
        own_pid: u32,
        found: bool,
    }

    unsafe extern "system" fn inspect_window(hwnd: HWND, lparam: LPARAM) -> i32 {
        let probe = unsafe { &mut *(lparam as *mut FullscreenProbe) };
        // 以下 Win32 调用只读窗口属性，全部按各自返回值判断；此回调不能 panic。
        unsafe {
            if IsWindowVisible(hwnd) == 0 || IsIconic(hwnd) != 0 {
                return 1;
            }
            let mut pid = 0u32;
            GetWindowThreadProcessId(hwnd, &mut pid);
            if pid == 0
                || probe.shell_pids.contains(&pid)
                || belongs_to_us(pid, &probe.parents, probe.own_pid)
            {
                return 1;
            }
            let style = GetWindowLongPtrW(hwnd, GWL_STYLE) as u32;
            if style & WS_CHILD != 0 {
                return 1;
            }
            let ex_style = GetWindowLongPtrW(hwnd, GWL_EXSTYLE) as u32;
            if is_transparent_overlay(ex_style) {
                return 1;
            }
            let mut rect: RECT = std::mem::zeroed();
            if GetWindowRect(hwnd, &mut rect) == 0 {
                return 1;
            }
            let monitor_handle = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
            if monitor_handle.is_null() {
                return 1;
            }
            let mut info: MONITORINFO = std::mem::zeroed();
            info.cbSize = size_of::<MONITORINFO>() as u32;
            if GetMonitorInfoW(monitor_handle, &mut info) == 0 {
                return 1;
            }
            if !is_fullscreen_geometry(style, IsZoomed(hwnd) != 0, &rect, &info.rcMonitor) {
                return 1;
            }
            // 被 DWM 隐藏（cloaked）的 UWP 后台窗口仍可能 IsWindowVisible，必须剔除。
            let mut cloaked = 0u32;
            let hr = DwmGetWindowAttribute(
                hwnd,
                DWMWA_CLOAKED as u32,
                &mut cloaked as *mut u32 as *mut c_void,
                size_of::<u32>() as u32,
            );
            if hr >= 0 && cloaked != 0 {
                return 1;
            }
            probe.found = true;
            0
        }
    }

    pub fn other_fullscreen() -> bool {
        let tree = process_tree();
        let mut probe = FullscreenProbe {
            parents: tree.parents,
            shell_pids: tree.shell_pids,
            own_pid: std::process::id(),
            found: false,
        };
        // SAFETY: inspect_window 只在本次同步 EnumWindows 调用期间借用 probe。
        unsafe {
            EnumWindows(
                Some(inspect_window),
                &mut probe as *mut FullscreenProbe as LPARAM,
            );
        }
        probe.found
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[test]
        fn adapters_are_classified_by_memory_and_architecture() {
            assert_eq!(
                classify_adapter(0x8086, 128 * MIB as u64, 8 * GIB, 0).0,
                "integrated"
            );
            assert_eq!(classify_adapter(0x8086, 8 * GIB, GIB, 0).0, "discrete");
            assert_eq!(classify_adapter(0x10DE, 8 * GIB, 16 * GIB, 0).0, "discrete");
            assert_eq!(
                classify_adapter(0x1002, 512 * MIB as u64, 8 * GIB, 0).0,
                "integrated"
            );
            assert_eq!(
                classify_adapter(0x1002, 12 * GIB, 16 * GIB, 0).0,
                "discrete"
            );
            assert_eq!(
                classify_adapter(0x1414, 0, 8 * GIB, DXGI_ADAPTER_FLAG_SOFTWARE).0,
                "software"
            );
            assert_eq!(classify_adapter(0x1234, 0, 8 * GIB, 0).0, "other");
        }

        #[test]
        fn ordinary_maximized_window_is_not_fullscreen() {
            let monitor = RECT {
                left: 0,
                top: 0,
                right: 2560,
                bottom: 1440,
            };
            let max_bounds = RECT {
                left: -8,
                top: -8,
                right: 2568,
                bottom: 1448,
            };
            let framed_max = WS_CAPTION | WS_THICKFRAME | WS_MAXIMIZE;
            assert!(!is_fullscreen_geometry(
                framed_max,
                true,
                &max_bounds,
                &monitor
            ));
            // 独占/无边框全屏：无标题栏与可调边框，覆盖整个显示器。
            assert!(is_fullscreen_geometry(
                0x80000000, false, &monitor, &monitor
            ));
            // 有边框的小窗口不触发；位于第二块屏幕的无边框全屏仍然触发。
            assert!(!is_fullscreen_geometry(
                WS_CAPTION | WS_THICKFRAME,
                false,
                &RECT {
                    left: 80,
                    top: 80,
                    right: 2480,
                    bottom: 1360
                },
                &monitor
            ));
            let monitor2 = RECT {
                left: 2560,
                top: 0,
                right: 4480,
                bottom: 1080,
            };
            assert!(is_fullscreen_geometry(
                0x80000000, false, &monitor2, &monitor2
            ));
        }

        #[test]
        fn transparent_overlay_is_not_a_fullscreen_app() {
            assert!(is_transparent_overlay(
                WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            ));
            assert!(is_transparent_overlay(WS_EX_TRANSPARENT));
            // 独占全屏/普通全屏弹出窗不一定是分层或工具窗。
            assert!(!is_transparent_overlay(0));
        }

        #[test]
        fn own_chrome_descendant_is_not_another_application() {
            let mut parents = HashMap::new();
            parents.insert(300, 200); // Chrome 主进程 ← Python 工作进程
            parents.insert(200, 100); // Python ← Rust 主进程
            assert!(belongs_to_us(300, &parents, 100));
            assert!(!belongs_to_us(301, &parents, 100));
            parents.insert(3, 3);
            assert!(!belongs_to_us(3, &parents, 100));
        }
    }
}

fn snapshot() -> Value {
    #[cfg(windows)]
    {
        let hw = windows_probe::hardware();
        let other = windows_probe::other_fullscreen();
        return json!({
            "ok": true,
            "supported": true,
            "integrated_only": hw.integrated_only,
            "has_integrated": hw.has_integrated,
            "has_discrete": hw.has_discrete,
            "adapters": hw.adapters,
            "other_fullscreen": other,
            "source": "dxgi+win32",
            "probe_error": hw.error,
        });
    }
    #[cfg(not(windows))]
    {
        json!({
            "ok": true,
            "supported": false,
            "integrated_only": false,
            "has_integrated": false,
            "has_discrete": false,
            "adapters": [],
            "other_fullscreen": false,
            "source": "unavailable",
        })
    }
}

pub async fn status() -> Response {
    json_with(StatusCode::OK, snapshot())
}
