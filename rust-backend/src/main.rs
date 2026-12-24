//! 冬冬音乐 · Rust 主后端
//!
//! Rust 对外提供唯一 HTTP 入口、桌面窗口的启动/托盘挂接并接管高频本地路径；
//! 尚未迁完的 musicdl/账号等能力，由内部兼容工作进程提供并只监听回环地址。
//! `--no-worker` 可以完全脱离 Python 启动，验证纯 Rust 的本地核心；`--no-shell` 用于无界面自动化。
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod config;
mod http_util;
mod performance;
mod playlists;
mod proxy;
mod web;

use axum::Router;
use axum::extract::DefaultBodyLimit;
use axum::routing::{any, get, post};
use config::ConfigStore;
use playlists::PlaylistStore;
use std::fs::OpenOptions;
use std::net::TcpListener as StdTcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU8, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};
use tokio::sync::watch;

#[derive(Clone)]
pub struct AppState {
    pub root: PathBuf,
    pub web_dir: PathBuf,
    pub web_root: PathBuf,
    pub config: Arc<ConfigStore>,
    pub playlists: Arc<PlaylistStore>,
    pub worker_addr: Option<String>,
    pub worker_state: Arc<AtomicU8>,
    pub port: u16,
    pub started: u64,
    pub shutdown: watch::Sender<bool>,
    pub we_roots: Vec<PathBuf>,
}

struct Options {
    root: PathBuf,
    port: u16,
    worker_port: Option<u16>,
    no_worker: bool,
    shell: bool,
    extra_we_roots: Vec<PathBuf>,
}

fn find_root(explicit: Option<PathBuf>) -> Result<PathBuf, String> {
    let mut seeds = Vec::new();
    if let Some(p) = explicit {
        seeds.push(p);
    }
    if let Ok(cwd) = std::env::current_dir() {
        seeds.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            seeds.extend(dir.ancestors().take(6).map(Path::to_path_buf));
        }
    }
    for seed in seeds {
        for cand in seed.ancestors().take(4) {
            if cand.join("web").join("app.js").is_file() && cand.join("app.py").is_file() {
                let resolved = std::fs::canonicalize(cand).map_err(|e| e.to_string())?;
                return Ok(plain_local_path(&resolved));
            }
        }
    }
    Err("找不到完整的程序文件（需要 web/app.js 与 app.py 位于同一文件夹）。请把发行 zip 整个解压到普通文件夹后，双击其中的「冬冬音乐.exe」或「启动 冬冬音乐.bat」。发布页旧版单独列出的启动器 exe 不能脱离完整包运行。".into())
}

/// `canonicalize` 在 Windows 上返回 `\\?\D:\...`。这个前缀适合 Rust 内部比对，
/// 但不能原样交给 Python：musicdl 用 pathvalidate 处理 work_dir 后会把混合斜杠路径截成
/// `\\?\D:/`，os.makedirs 随之失败，所有在线播放都无法建立音源客户端。交给 Python 的
/// 参数/工作目录必须是普通盘符或 UNC 路径；Rust 自己仍使用规范化后的路径做边界检查。
fn plain_local_path(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        let raw = path.as_os_str().to_string_lossy();
        if let Some(rest) = raw.strip_prefix(r"\\?\UNC\") {
            return PathBuf::from(format!(r"\\{rest}"));
        }
        if let Some(rest) = raw.strip_prefix(r"\\?\") {
            let b = rest.as_bytes();
            if b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && b[2] == b'\\' {
                return PathBuf::from(rest);
            }
        }
    }
    path.to_path_buf()
}

fn parse_options() -> Result<Options, String> {
    let mut root = None;
    let mut port = 8765u16;
    let mut worker_port = None;
    let mut no_worker = false;
    let mut shell = true;
    let mut extra_we_roots = Vec::new();
    for arg in std::env::args().skip(1) {
        if let Some(v) = arg.strip_prefix("--root=") {
            root = Some(PathBuf::from(v));
        } else if let Some(v) = arg.strip_prefix("--port=") {
            port = v.parse().map_err(|_| "--port 需要 1024..65535")?;
        } else if let Some(v) = arg.strip_prefix("--worker-port=") {
            worker_port = Some(v.parse().map_err(|_| "--worker-port 需要端口号")?);
        } else if arg == "--no-worker" {
            no_worker = true;
        } else if arg == "--no-shell" {
            shell = false;
        } else if let Some(v) = arg.strip_prefix("--we-root=") {
            extra_we_roots.push(PathBuf::from(v));
        } else if arg == "--help" || arg == "-h" {
            println!(
                "dd-music-rs [--root=DIR] [--port=8765] [--worker-port=18765] [--no-worker] [--no-shell] [--we-root=DIR]"
            );
            std::process::exit(0);
        } else {
            return Err(format!("未知参数: {arg}（--help 查看用法）"));
        }
    }
    if !(1024..=65535).contains(&port) {
        return Err("--port 需要 1024..65535".into());
    }
    Ok(Options {
        root: find_root(root)?,
        port,
        worker_port,
        no_worker,
        shell,
        extra_we_roots,
    })
}

fn port_free(port: u16) -> bool {
    StdTcpListener::bind(("127.0.0.1", port)).is_ok()
}

fn pick_worker_port(preferred: Option<u16>, public: u16) -> Result<u16, String> {
    let base = preferred.unwrap_or_else(|| {
        if public <= 55535 {
            public + 10000
        } else {
            public - 10000
        }
    });
    for p in base..=base.saturating_add(30) {
        if p >= 1024 && p != public && port_free(p) {
            return Ok(p);
        }
    }
    Err("找不到空闲的兼容工作进程端口".into())
}

/// 完整发行包自带 python\\python.exe 和全部依赖，普通用户解压后无需安装任何东西。
/// 选择顺序：显式 DD_PYTHON → 包内便携运行时 → 首次运行创建的 .venv → PATH。
fn python_executable(root: &Path) -> (String, bool) {
    if let Ok(explicit) = std::env::var("DD_PYTHON") {
        if !explicit.trim().is_empty() {
            return (explicit, false);
        }
    }
    let bundled = root.join("python").join("python.exe");
    if bundled.is_file() {
        return (bundled.to_string_lossy().into_owned(), true);
    }
    let local = root.join(".venv").join("Scripts").join("python.exe");
    if local.is_file() {
        return (local.to_string_lossy().into_owned(), false);
    }
    // 完整包应带 python\\，但用户可能漏解压/误删了它。此时不能悄悄回退到 PATH
    // 上的其他 Python 或声称“这台电脑没装 Python”，要把内置运行时缺失说清楚。
    let expected = root
        .join("python")
        .join(".dd-bundled-runtime.json")
        .is_file()
        || std::fs::read_to_string(root.join("release-manifest.json"))
            .map(|s| s.contains("\"pythonBundled\": true"))
            .unwrap_or(false);
    if expected {
        return (bundled.to_string_lossy().into_owned(), true);
    }
    ("python".into(), false)
}

fn spawn_worker(
    root: &Path,
    port: u16,
    ui_port: Option<u16>,
) -> Result<(Child, u64, bool), String> {
    let root = plain_local_path(root);
    let (python, bundled) = python_executable(&root);
    let log_path = root.join("runtime").join("rust-backend-python.log");
    if let Some(parent) = log_path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    // 日志跨启动追加。只分析本次启动后新增的内容，不能用上次的报错误诊这一次。
    let log_offset = std::fs::metadata(&log_path).map(|m| m.len()).unwrap_or(0);
    let log = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)
        .map_err(|e| format!("打不开兼容进程日志: {e}"))?;
    let log_err = log.try_clone().map_err(|e| e.to_string())?;
    let mut cmd = Command::new(&python);
    cmd.arg("-X")
        .arg("utf8")
        .arg(root.join("app.py"))
        .arg(format!("--port={port}"));
    if let Some(ui_port) = ui_port {
        cmd.arg(format!("--ui-port={ui_port}"));
    } else {
        cmd.arg("--no-window").arg("--no-tray");
    }
    cmd.current_dir(root)
        .stdin(Stdio::null())
        .stdout(Stdio::from(log))
        .stderr(Stdio::from(log_err));
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    cmd.spawn()
        .map(|child| (child, log_offset, bundled))
        .map_err(|e| format!("无法启动 Python 解释器（{python}）：{e}"))
}

/// 工作进程能启动却在导入依赖时退出，spawn() 仍会成功；必须读取它新写入的日志
/// 才能把“点了没反应”变成用户看得懂的缺包说明。
fn diagnose_worker_exit(
    root: &Path,
    started: bool,
    bundled: bool,
    log_path: &Path,
    log_offset: u64,
) -> String {
    let bytes = std::fs::read(log_path).unwrap_or_default();
    let start = usize::try_from(log_offset).unwrap_or(0).min(bytes.len());
    let tail_start = start.max(bytes.len().saturating_sub(65_536));
    let fresh = String::from_utf8_lossy(&bytes[tail_start..]);
    let lines: Vec<&str> = fresh
        .lines()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .collect();
    let missing = lines
        .iter()
        .rev()
        .find(|s| s.starts_with("ModuleNotFoundError: No module named"))
        .copied();
    let summary = lines
        .iter()
        .rev()
        .find(|s| {
            s.starts_with("ModuleNotFoundError:")
                || s.starts_with("ImportError:")
                || s.starts_with("OSError:")
                || s.starts_with("SyntaxError:")
        })
        .copied()
        .or_else(|| lines.last().copied())
        .unwrap_or("Python 工作进程未写出错误详情");
    let log = log_path.display();
    if let Some(line) = missing {
        let module = line.split('\'').nth(1).unwrap_or("第三方包");
        if bundled {
            return format!(
                "Python 内置运行环境缺少依赖：{module}。\n\n完整发行包应自带 Python 和全部依赖；出现此提示通常表示解压不完整、python 文件夹被删除或被安全软件隔离，或设置了不匹配的 DD_PYTHON。\n请单击「确定」关闭本提示，重新下载并完整解压发行 zip（不要只复制 exe 或部分文件夹）；若安全软件隔离了文件，请先恢复并信任本包。\n若仍无法启动，可双击同目录「首次运行.bat」尝试创建备用本地环境（该修复方式需要联网和本机 Python 3.10+），并把日志发给维护者。\n\n详细原因：{line}\n日志：{log}\n程序目录：{}",
                root.display()
            );
        }
        return format!(
            "Python 播放环境缺少依赖：{module}。\n\n这不是压缩包或冬冬音乐.exe 损坏，无需重新下载 exe。\n请单击「确定」关闭本提示，然后双击本文件夹里的「首次运行.bat」。\n它会为冬冬音乐创建独立的 .venv 环境并安装 requirements.txt 中的全部依赖（首次需要联网，可能要几分钟），不会改动系统 Python 的其他包；完成后会自动重新打开播放器。\n\n详细原因：{line}\n日志：{log}"
        );
    }
    if !started {
        if bundled {
            return format!(
                "Python 内置运行环境没有成功启动。\n\n请重新下载并完整解压发行 zip，确认 python 文件夹完整且未被安全软件隔离。\n如果仍失败，可双击「首次运行.bat」尝试创建备用本地环境，并把下面的日志发给维护者。\n\n最后一条错误：{summary}\n日志：{log}\n程序目录：{}",
                root.display()
            );
        }
        return format!(
            "Python 播放环境没有成功启动。\n\n请双击本文件夹里的「首次运行.bat」，检查并安装运行依赖（需要本机有 Python 3.10 或更高版本）；装好后会自动重新打开播放器。\n如果已经运行过首次安装仍失败，请把下面的日志发给维护者。\n\n最后一条错误：{summary}\n日志：{log}\n程序目录：{}",
            root.display()
        );
    }
    if bundled {
        return format!(
            "Python 内置工作进程在运行中意外退出，冬冬音乐已停止。\n\n请重新双击「冬冬音乐.exe」；如果反复出现，请重新完整解压发行包，并把下面的日志发给维护者。\n\n最后一条错误：{summary}\n日志：{log}\n程序目录：{}",
            root.display()
        );
    }
    format!(
        "Python 播放工作进程在运行中意外退出，冬冬音乐已停止。\n\n请重新双击「冬冬音乐.exe」；如果反复出现，请双击「首次运行.bat」重新检查运行环境，并把下面的日志发给维护者。\n\n最后一条错误：{summary}\n日志：{log}\n程序目录：{}",
        root.display()
    )
}

#[cfg(windows)]
fn attach_worker_job(child: &Child) -> Option<std::os::windows::io::OwnedHandle> {
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
        SetInformationJobObject,
    };
    unsafe {
        let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if job.is_null() {
            eprintln!("[警告] 无法创建兼容进程回收 Job，将仅使用正常退出清理。");
            return None;
        }
        let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let configured = SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        );
        if configured == 0 || AssignProcessToJobObject(job, child.as_raw_handle() as HANDLE) == 0 {
            CloseHandle(job);
            eprintln!(
                "[警告] 无法把兼容进程加入回收 Job，将仅使用正常退出清理（查看其他错误可查任务管理器）。"
            );
            return None;
        }
        // Job 句柄由 Rust 持有；即使 Rust 被强制结束、关闭控制台窗口而没走到下面的清理，
        // Windows 关闭最后一个句柄时也会杀掉这个 Job 里的工作进程及其子进程。
        Some(OwnedHandle::from_raw_handle(
            job as std::os::windows::io::RawHandle,
        ))
    }
}

fn wallpaper_roots(root: &Path, explicit: &[PathBuf], pick: &str) -> Vec<PathBuf> {
    let mut roots = Vec::new();
    let mut push = |p: PathBuf| {
        if let Ok(p) = std::fs::canonicalize(&p) {
            if p.is_dir() && !roots.contains(&p) {
                roots.push(p);
            }
        }
    };
    for p in explicit {
        push(p.clone());
    }
    let mut candidates = Vec::new();
    for drive in ['C', 'D', 'E', 'F', 'G'] {
        for sub in [
            r"Program Files (x86)\Steam",
            r"Program Files\Steam",
            "Steam",
            "SteamLibrary",
        ] {
            candidates.push(format!(
                "{drive}:\\{sub}\\steamapps\\common\\wallpaper_engine\\config.json"
            ));
        }
    }
    if let Some(home) = std::env::var_os("HOME") {
        candidates.push(
            PathBuf::from(home)
                .join(".steam/steam/steamapps/common/wallpaper_engine/config.json")
                .to_string_lossy()
                .into_owned(),
        );
    }
    for cand in candidates {
        let p = PathBuf::from(&cand);
        if p.is_file() {
            if let Some(install_dir) = p.parent() {
                push(install_dir.to_path_buf());
                if let Some(workshop) = install_dir
                    .parent()
                    .and_then(Path::parent)
                    .map(|p| p.join("workshop"))
                {
                    push(workshop);
                }
            }
            break;
        }
    }
    // 已选壁纸若来自其他 Steam 库，以它所在的 workshop 根作为放行范围，不开放整个磁盘。
    if !pick.is_empty() {
        let selected = Path::new(pick);
        if let Some(workshop) = selected.ancestors().find(|a| {
            a.file_name()
                .and_then(|s| s.to_str())
                .is_some_and(|s| s.eq_ignore_ascii_case("workshop"))
        }) {
            push(workshop.to_path_buf());
        }
    }
    let _ = root;
    roots
}

#[tokio::main]
async fn main() {
    if let Err(e) = run().await {
        eprintln!("dd-music-rs 启动失败: {e}");
        // 发行版是 windows_subsystem=windows，双击时不会留下控制台；错误只写 stderr 会表现为“点了没反应”。
        // 自动化可用 DD_NO_ERROR_DIALOG=1 禁止模态框，避免错误路径测试被卡住。
        #[cfg(windows)]
        if std::env::var_os("DD_NO_ERROR_DIALOG").is_none() {
            use windows_sys::Win32::UI::WindowsAndMessaging::{MB_ICONERROR, MB_OK, MessageBoxW};
            let text: Vec<u16> = format!("冬冬音乐启动失败\n\n{e}\0")
                .encode_utf16()
                .collect();
            let caption: Vec<u16> = "冬冬音乐 · 无法启动\0".encode_utf16().collect();
            unsafe {
                MessageBoxW(
                    std::ptr::null_mut(),
                    text.as_ptr(),
                    caption.as_ptr(),
                    MB_OK | MB_ICONERROR,
                );
            }
        }
        std::process::exit(1);
    }
}

/// 双击第二次时只把已有播放器的窗口叫回来，不再拉起第二套 Rust + 兼容进程。
async fn reveal_existing_rust(port: u16) -> bool {
    use axum::http::{HeaderMap, HeaderValue, Method, StatusCode};
    use http_body_util::BodyExt;
    use tokio::task::JoinSet;
    use tokio::time::{Duration, Instant, timeout, timeout_at};

    // 实例探测只看身份，不取会顺带访问 Python 的完整 health。探测与 POST 都必须有总时限。
    async fn is_rust_instance(addr: &str, path: &str) -> bool {
        let read = async {
            let response = proxy::call(
                addr,
                Method::GET,
                path,
                &HeaderMap::new(),
                hyper::body::Bytes::new(),
            )
            .await
            .ok()?;
            if response.status() != StatusCode::OK {
                return None;
            }
            let body = response.into_body().collect().await.ok()?.to_bytes();
            let value = serde_json::from_slice::<serde_json::Value>(&body).ok()?;
            (value.get("engine").and_then(|v| v.as_str()) == Some("rust")).then_some(())
        };
        matches!(
            timeout(Duration::from_millis(300), read).await,
            Ok(Some(()))
        )
    }
    async fn probe(addr: &str) -> bool {
        if is_rust_instance(addr, "/api/ping").await {
            return true;
        }
        // 过渡兼容尚在运行的旧版 Rust（只有 /api/health）；新版正常路径只走上面的纯原生 ping。
        is_rust_instance(addr, "/api/health").await
    }

    // Windows 上关闭/受防火墙丢弃的回环端口不会立刻 RST，会 SYN 重试数秒。
    // 以前按端口串行 connect（每个 3 秒），冷启动甚至要空等约 40 秒。所有候选并发且统一限时，
    // 本机 drop 的端口最多只让冷启动多等这一小段预算。
    let mut probes = JoinSet::new();
    for candidate in port..=port.saturating_add(19) {
        let addr = format!("127.0.0.1:{candidate}");
        probes.spawn(async move { if probe(&addr).await { Some(addr) } else { None } });
    }
    let deadline = Instant::now() + Duration::from_millis(650);
    let mut existing = None;
    loop {
        match timeout_at(deadline, probes.join_next()).await {
            Ok(Some(Ok(Some(addr)))) => {
                // 响应可能不是按端口顺序回来；保留真正答复的地址，后续 POST 限时送达。
                existing = Some(addr);
                break;
            }
            Ok(Some(_)) => continue,
            _ => break,
        }
    }
    probes.abort_all();
    let Some(addr) = existing else {
        return false;
    };
    let mut headers = HeaderMap::new();
    headers.insert(
        axum::http::header::CONTENT_TYPE,
        HeaderValue::from_static("application/json"),
    );
    let _ = timeout(Duration::from_millis(1200), async {
        if let Ok(response) = proxy::call(
            &addr,
            Method::POST,
            "/api/tray/action",
            &headers,
            hyper::body::Bytes::from_static(br#"{"action":"open"}"#),
        )
        .await
        {
            let _ = response.into_body().collect().await;
        }
    })
    .await;
    true
}

async fn run() -> Result<(), String> {
    let opts = parse_options()?;
    if opts.shell && !opts.no_worker && reveal_existing_rust(opts.port).await {
        println!("已有 Rust 版冬冬音乐在运行，已请求唤回窗口。");
        return Ok(());
    }
    let root = opts.root;
    let runtime = root.join("runtime");
    std::fs::create_dir_all(&runtime).map_err(|e| e.to_string())?;
    let web_dir = root.join("web");
    let web_root = std::fs::canonicalize(&web_dir).map_err(|e| format!("找不到 web 目录: {e}"))?;
    let config = Arc::new(ConfigStore::open(&root));
    let playlists = Arc::new(PlaylistStore::open(&runtime.join("playlists.json")));
    let pick = config
        .appearance()
        .get("we_pick")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let we_roots = wallpaper_roots(&root, &opts.extra_we_roots, &pick);

    // 先监听公开端口，再拉起兼容进程。公开端口只绑定 127.0.0.1。
    let listener = {
        let mut bound = None;
        for port in opts.port..=opts.port.saturating_add(19) {
            if let Ok(l) = tokio::net::TcpListener::bind(("127.0.0.1", port)).await {
                bound = Some((l, port));
                break;
            }
        }
        bound.ok_or_else(|| format!("127.0.0.1:{}..+19 端口都被占用", opts.port))?
    };
    let (listener, port) = listener;
    #[cfg(windows)]
    let mut worker_job_guard: Option<std::os::windows::io::OwnedHandle> = None;
    #[cfg(not(windows))]
    let worker_job_guard: Option<()> = None;
    let mut worker_log_offset = 0u64;
    let mut worker_bundled = false;
    let selected_bundled = python_executable(&root).1;
    let (worker_addr, child, worker_state) = if opts.no_worker {
        (None, None, Arc::new(AtomicU8::new(3)))
    } else {
        match pick_worker_port(opts.worker_port, port).and_then(|wp| {
            let ui_port = opts.shell.then_some(port);
            spawn_worker(&root, wp, ui_port)
                .map(|(c, log_offset, bundled)| (wp, c, log_offset, bundled))
        }) {
            Ok((wp, c, log_offset, bundled)) => {
                worker_log_offset = log_offset;
                worker_bundled = bundled;
                #[cfg(windows)]
                {
                    worker_job_guard = attach_worker_job(&c);
                }
                (
                    Some(format!("127.0.0.1:{wp}")),
                    Some(c),
                    Arc::new(AtomicU8::new(0)),
                )
            }
            Err(e) => {
                if opts.shell {
                    let hint = if selected_bundled {
                        "内置 Python 运行环境无法启动。完整发行包应自带 python\\python.exe，请重新下载并完整解压 zip，确认 python 文件夹及其 DLL 未被删除或被安全软件隔离。\n若仍失败，可尝试双击本文件夹里的「首次运行.bat」创建备用本地环境，并把日志发给维护者。"
                    } else {
                        "没有可用的 Python 3 播放环境。\n如果这台电脑还没装 Python：请安装 Python 3.10 或更高版本的完整版（安装时勾选 Add python.exe to PATH）。\n如果已经装过 Python：请双击本文件夹里的「首次运行.bat」，它会自动创建本软件的独立环境并安装依赖，完成后会重新打开播放器。"
                    };
                    return Err(format!(
                        "{e}。\n\n{hint}\n\n启动器日志：{}",
                        root.join("runtime")
                            .join("rust-backend-python.log")
                            .display()
                    ));
                }
                eprintln!("[警告] {e}；将以 Rust 原生能力继续运行（旧音乐源接口会返回 503）。");
                (None, None, Arc::new(AtomicU8::new(2)))
            }
        }
    };
    let (shutdown, _) = watch::channel(false);
    let started = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let state = AppState {
        root: root.clone(),
        web_dir,
        web_root,
        config,
        playlists,
        worker_addr,
        worker_state,
        port,
        started,
        shutdown,
        we_roots,
    };
    // 用户从托盘退出时 Python 托盘宿主先结束；Rust 不能留下一个只监听的空壳。
    // 这里只观察自己拉起的 Child 句柄，不按映像名/端口寻找或结束别的进程。
    let worker_failure: Arc<Mutex<Option<String>>> = Arc::new(Mutex::new(None));
    let child = Arc::new(Mutex::new(child));
    if state.worker_addr.is_some() {
        let watched = Arc::clone(&child);
        let shutdown_on_exit = state.shutdown.clone();
        let watched_failure = Arc::clone(&worker_failure);
        let watched_ready = Arc::clone(&state.worker_state);
        let watched_root = root.clone();
        let watched_log = runtime.join("rust-backend-python.log");
        tokio::spawn(async move {
            loop {
                let exited: Option<(String, bool)> = match watched.lock() {
                    Ok(mut slot) => match slot.as_mut() {
                        Some(proc) => match proc.try_wait() {
                            Ok(Some(status)) => Some((status.to_string(), status.success())),
                            Ok(None) => None,
                            Err(e) => Some((e.to_string(), false)),
                        },
                        None => Some(("工作进程句柄已不存在".into(), false)),
                    },
                    Err(_) => Some(("无法读取工作进程状态".into(), false)),
                };
                if let Some((status, clean_exit)) = exited {
                    // 两种正常结束都不应再弹失败框：
                    // 1. /api/shutdown 已让 Rust 进入主动关闭（intentional）。
                    // 2. 托盘「退出冬冬音乐」或空闲退出在 Python 侧走 os._exit(0)，
                    //    没经过 Rust 的 HTTP 接口；退出码 0 本身就是成功，必须按
                    //    ExitStatus::success() 判断，不能只看 intentional。
                    // 仅非零/异常退出才诊断为意外失败；两种正常结束都由下面通知
                    // Rust 优雅停止并返回 0。
                    let intentional = *shutdown_on_exit.borrow();
                    if !intentional && !clean_exit {
                        let started = watched_ready.load(Ordering::Relaxed) == 1;
                        let mut message = diagnose_worker_exit(
                            &watched_root,
                            started,
                            worker_bundled,
                            &watched_log,
                            worker_log_offset,
                        );
                        if status != "exit code: 0" && status != "exit code: 1" {
                            message.push_str(&format!("\n进程状态：{status}"));
                        }
                        if let Ok(mut slot) = watched_failure.lock() {
                            *slot = Some(message);
                        }
                    }
                    let _ = shutdown_on_exit.send(true);
                    break;
                }
                tokio::time::sleep(std::time::Duration::from_millis(400)).await;
            }
        });
    }
    let app = Router::new()
        .route("/", get(web::index))
        .route("/index.html", get(web::index))
        .route("/favicon.ico", get(web::favicon))
        .route("/web/{*rel}", get(web::asset))
        .route("/api/ping", get(web::instance_ping))
        .route("/api/health", get(web::health))
        .route("/api/about", get(web::about))
        .route("/api/changelog", get(web::changelog))
        .route("/api/assetver", get(web::assetver))
        .route("/api/config", get(web::get_config).post(web::update_config))
        .route("/api/performance", get(performance::status))
        .route("/api/pl", get(playlists::overview))
        .route("/api/pl/songs", get(playlists::songs))
        .route("/api/pl/export", get(playlists::export))
        .route("/api/pl/new", post(playlists::new_list))
        .route("/api/pl/rename", post(playlists::rename))
        .route("/api/pl/delete", post(playlists::delete))
        .route("/api/pl/like", post(playlists::like))
        .route("/api/pl/add", post(playlists::add_remove))
        .route("/api/pl/remove", post(playlists::remove))
        .route("/api/pl/reorder", post(playlists::reorder))
        .route("/api/pl/import", post(playlists::import))
        .route("/api/media", get(web::media))
        .route("/weweb/{token}/{*rel}", get(web::weweb))
        .route("/api/shutdown", post(web::shutdown))
        .fallback(any(proxy::forward))
        .layer(DefaultBodyLimit::max(32 * 1024 * 1024))
        .with_state(state.clone());

    println!(
        "冬冬音乐 Rust 后端 v{} · 原生入口 http://127.0.0.1:{port}",
        env!("CARGO_PKG_VERSION")
    );
    println!("  项目根: {}", root.display());
    match &state.worker_addr {
        Some(addr) => println!("  Python 兼容工作进程: {addr}（只承接尚未迁移的旧能力）"),
        None => println!("  独立核心模式：没有 Python 工作进程，仅提供本地原生 API"),
    }
    println!(
        "  原生: 静态前端 / 配置 / 歌单 / 媒体范围流 / 壁纸文件；Ctrl+C 或 POST /api/shutdown 结束"
    );

    if let Some(addr) = state.worker_addr.clone() {
        let probe = state.clone();
        tokio::spawn(async move {
            for _ in 0..900 {
                if proxy::ping(&addr).await {
                    probe.worker_state.store(1, Ordering::Relaxed);
                    println!("  兼容工作进程已就绪");
                    return;
                }
                tokio::time::sleep(std::time::Duration::from_millis(200)).await;
            }
            probe.worker_state.store(2, Ordering::Relaxed);
            eprintln!(
                "  [警告] 兼容工作进程在等待窗口内未就绪，查看 runtime/rust-backend-python.log"
            );
        });
    }

    let mut rx = state.shutdown.subscribe();
    let graceful = async move {
        tokio::select! {
            _ = rx.changed() => {},
            _ = tokio::signal::ctrl_c() => {},
        }
    };
    let served = axum::serve(listener, app)
        .with_graceful_shutdown(graceful)
        .await;

    // 只清理自己拉起的子进程，绝不按端口或进程名寻找别的 Python。
    // 给兼容进程留足执行关窗/收托盘的时间（它自己会在约 0.5 秒后退出），超时才强制回收。
    if let Some(addr) = &state.worker_addr {
        let _ = proxy::call(
            addr,
            axum::http::Method::POST,
            "/api/shutdown",
            &axum::http::HeaderMap::new(),
            hyper::body::Bytes::new(),
        )
        .await;
        for _ in 0..30 {
            let exited = match child.lock() {
                Ok(mut slot) => match slot.as_mut() {
                    Some(proc) => !matches!(proc.try_wait(), Ok(None)),
                    None => true,
                },
                Err(_) => true,
            };
            if exited {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(100)).await;
        }
    }
    let mut own_child = child.lock().ok().and_then(|mut slot| slot.take());
    if let Some(proc) = own_child.as_mut() {
        let _ = proc.kill();
        let _ = proc.wait();
    }
    drop(worker_job_guard);
    served.map_err(|e| e.to_string())?;
    if let Some(reason) = worker_failure.lock().ok().and_then(|mut slot| slot.take()) {
        return Err(reason);
    }
    println!("Rust 后端已停止");
    Ok(())
}
