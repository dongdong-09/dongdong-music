//! Rust 原生接管的 HTTP 面：静态前端、配置、健康检查、本地媒体/壁纸静态文件和有界流式读取。
use crate::http_util::{error, json_with};
use crate::{AppState, proxy};
use axum::Json;
use axum::body::Body;
use axum::extract::{Path, Query, State};
use axum::http::{HeaderMap, HeaderValue, Method, StatusCode, header};
use axum::response::{IntoResponse, Response};
use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use http_body_util::BodyExt;
use hyper::body::Bytes;
use serde_json::{Map, Value, json};
use std::collections::hash_map::DefaultHasher;
use std::hash::{Hash, Hasher};
use std::path::{Component, PathBuf};
use std::sync::atomic::Ordering;
use tokio::fs::File;
use tokio::io::{AsyncReadExt, AsyncSeekExt};
use tokio_util::io::ReaderStream;

const APP_VERSION: &str = "1.4.2";
const APP_BUILD: &str = "2026-12-21";

/// 兼容工作进程仍在时，读它的真实在线引擎状态；Rust 只读本机回环，不启动 sidecar。
async fn worker_health(state: &AppState) -> Option<Value> {
    if state.worker_state.load(Ordering::Relaxed) != 1 {
        return None;
    }
    let addr = state.worker_addr.as_deref()?;
    // health/about 是启动时轮询的轻量接口，不能被忙碌或半关闭的兼容进程无限拖住。
    let read = async {
        let response = proxy::call(
            addr,
            Method::GET,
            "/api/health",
            &HeaderMap::new(),
            Bytes::new(),
        )
        .await
        .ok()?;
        if response.status() != StatusCode::OK {
            return None;
        }
        let body = response.into_body().collect().await.ok()?.to_bytes();
        serde_json::from_slice(&body).ok()
    };
    tokio::time::timeout(std::time::Duration::from_millis(900), read)
        .await
        .ok()
        .flatten()
}

/// 单实例探测专用：纯 Rust 内存响应，不读取配置、不访问 Python，也不受兼容进程忙碌影响。
pub async fn instance_ping() -> Response {
    json_with(
        StatusCode::OK,
        json!({"ok": true, "engine": "rust", "pid": std::process::id()}),
    )
}

fn mime(path: &std::path::Path) -> &'static str {
    match path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase()
        .as_str()
    {
        "html" | "htm" => "text/html; charset=utf-8",
        "js" | "mjs" => "text/javascript; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "json" => "application/json; charset=utf-8",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "webp" => "image/webp",
        "gif" => "image/gif",
        "ico" => "image/x-icon",
        "avif" => "image/avif",
        "bmp" => "image/bmp",
        "mp4" | "m4v" => "video/mp4",
        "webm" => "video/webm",
        "mov" => "video/quicktime",
        "mkv" => "video/x-matroska",
        "mp3" => "audio/mpeg",
        "flac" => "audio/flac",
        "wav" => "audio/wav",
        "m4a" => "audio/mp4",
        "ogg" | "oga" => "audio/ogg",
        "opus" => "audio/opus",
        "woff2" => "font/woff2",
        "woff" => "font/woff",
        "ttf" => "font/ttf",
        "txt" => "text/plain; charset=utf-8",
        "xml" => "application/xml",
        "wasm" => "application/wasm",
        "map" => "application/json",
        _ => "application/octet-stream",
    }
}

fn parse_range(raw: &str, size: u64) -> Option<(u64, u64)> {
    if size == 0 {
        return None;
    }
    let spec = raw.strip_prefix("bytes=")?;
    if spec.contains(',') {
        return None;
    }
    let (a, b) = spec.split_once('-')?;
    if a.trim().is_empty() {
        let suffix: u64 = b.trim().parse().ok()?;
        if suffix == 0 {
            return None;
        }
        return Some((size.saturating_sub(suffix), size - 1));
    }
    let start: u64 = a.trim().parse().ok()?;
    if start >= size {
        return None;
    }
    let end = if b.trim().is_empty() {
        size - 1
    } else {
        b.trim().parse::<u64>().ok()?.min(size - 1)
    };
    if start > end {
        None
    } else {
        Some((start, end))
    }
}

/// 分块流式发送文件；音频拖动只 seek 到需要的字节区间，不把整个文件读入内存。
pub async fn serve_file(path: PathBuf, headers: &HeaderMap) -> Response {
    let Ok(mut file) = File::open(&path).await else {
        return error(StatusCode::NOT_FOUND, "not found");
    };
    let Ok(meta) = file.metadata().await else {
        return error(StatusCode::NOT_FOUND, "not found");
    };
    let size = meta.len();
    let range = headers
        .get(header::RANGE)
        .and_then(|v| v.to_str().ok())
        .and_then(|r| parse_range(r, size));
    let (status, start, end) = match range {
        Some((s, e)) => (StatusCode::PARTIAL_CONTENT, s, e),
        None => (StatusCode::OK, 0, size.saturating_sub(1)),
    };
    let length = if size == 0 { 0 } else { end - start + 1 };
    let mut response = Response::builder()
        .status(status)
        .header(header::CONTENT_TYPE, mime(&path))
        .header(header::ACCEPT_RANGES, "bytes")
        .header(header::CONTENT_LENGTH, length.to_string())
        .header(header::CACHE_CONTROL, "no-store");
    if status == StatusCode::PARTIAL_CONTENT {
        response = response.header(header::CONTENT_RANGE, format!("bytes {start}-{end}/{size}"));
    }
    if size == 0 || length == 0 {
        return response
            .body(Body::empty())
            .unwrap_or_else(|_| StatusCode::INTERNAL_SERVER_ERROR.into_response());
    }
    if let Err(e) = file.seek(std::io::SeekFrom::Start(start)).await {
        return error(StatusCode::INTERNAL_SERVER_ERROR, e.to_string());
    }
    // ReaderStream 默认只有 4 KiB 缓冲；大媒体/前端包会产生大量小块读取和调度。
    // 用 64 KiB 缓冲（仍保持有界流式内存）提高连续读吞吐，不把大文件整体读进内存。
    let body = Body::from_stream(ReaderStream::with_capacity(file.take(length), 64 * 1024));
    response
        .body(body)
        .unwrap_or_else(|_| StatusCode::INTERNAL_SERVER_ERROR.into_response())
}

pub async fn index(State(state): State<AppState>, headers: HeaderMap) -> Response {
    serve_file(state.web_dir.join("index.html"), &headers).await
}

pub async fn favicon(State(state): State<AppState>, headers: HeaderMap) -> Response {
    serve_file(state.root.join("icon.ico"), &headers).await
}

pub async fn asset(
    State(state): State<AppState>,
    Path(rel): Path<String>,
    headers: HeaderMap,
) -> Response {
    let rel_path = std::path::Path::new(&rel);
    if rel_path
        .components()
        .any(|c| !matches!(c, Component::Normal(_) | Component::CurDir))
    {
        return error(StatusCode::FORBIDDEN, "forbidden");
    }
    let path = state.web_dir.join(rel_path);
    let Ok(canon) = tokio::fs::canonicalize(&path).await else {
        return error(StatusCode::NOT_FOUND, "not found");
    };
    if !canon.starts_with(&state.web_root) {
        return error(StatusCode::FORBIDDEN, "forbidden");
    }
    if !tokio::fs::metadata(&canon).await.is_ok_and(|m| m.is_file()) {
        return error(StatusCode::NOT_FOUND, "not found");
    }
    serve_file(canon, &headers).await
}

pub async fn health(State(state): State<AppState>) -> Response {
    let code = state.worker_state.load(Ordering::Relaxed);
    let worker = match code {
        1 => "ready",
        2 => "unavailable",
        _ if state.worker_addr.is_some() => "starting",
        _ => "off",
    };
    let cfg = state.config.get();
    let details = worker_health(&state).await;
    let online_engine = details
        .as_ref()
        .and_then(|d| d.get("engine"))
        .and_then(Value::as_str)
        .unwrap_or("");
    let legacy = online_engine == "musicdl-legacy";
    let online_sources = details
        .as_ref()
        .and_then(|d| d.get("sources"))
        .and_then(Value::as_u64)
        .unwrap_or(if legacy { 57 } else { 0 });
    let go_version = details
        .as_ref()
        .and_then(|d| d.get("goVersion"))
        .and_then(Value::as_str)
        .unwrap_or("v1.1.11");
    json_with(
        StatusCode::OK,
        json!({
            "ok": true, "engine": "rust", "rust": env!("CARGO_PKG_VERSION"),
            "musicdl": if code == 1 && legacy { Some("2.14.2") } else { None }, "import_error": null,
            "onlineEngine": if online_engine.is_empty() { None } else { Some(online_engine) },
            "onlineEngineLabel": details.as_ref().and_then(|d| d.get("engineLabel")).cloned().unwrap_or(Value::Null),
            "goVersion": if legacy || code != 1 { None } else { Some(go_version) },
            "backend": details.as_ref().and_then(|d| d.get("backend")).cloned().unwrap_or(Value::Null),
            "sources": online_sources, "save_dir": cfg.get("save_dir"),
            "pid": std::process::id(), "started": state.started,
            "app": APP_VERSION, "frameless": cfg.get("frameless").and_then(Value::as_bool).unwrap_or(true),
            "worker": worker, "capabilities": {
                "native": ["static", "range-stream", "config", "playlists", "media", "wallpaper-files"],
                "compat": ["online-search", "resolve", "download", "stream-proxy", "accounts", "desktop-lyrics", "wallpaper-scan"]
            }
        }),
    )
}

pub async fn about(State(state): State<AppState>) -> Response {
    let cfg = state.config.get();
    let ready = state.worker_state.load(Ordering::Relaxed) == 1;
    let details = worker_health(&state).await;
    let online_engine = details
        .as_ref()
        .and_then(|d| d.get("engine"))
        .and_then(Value::as_str)
        .unwrap_or("");
    let legacy = online_engine == "musicdl-legacy";
    let go_version = details
        .as_ref()
        .and_then(|d| d.get("goVersion"))
        .and_then(Value::as_str)
        .unwrap_or("v1.1.11");
    let online_sources = details
        .as_ref()
        .and_then(|d| d.get("sources"))
        .and_then(Value::as_u64)
        .unwrap_or(if legacy && ready { 57 } else { 0 });
    let online_license = if legacy {
        json!({"name": "musicdl（旧版在线引擎）", "version": "2.14.2", "license": "PolyForm Noncommercial 1.0.0", "url": "https://github.com/CharlesPikachu/musicdl", "note": "仅在显式回滚配置时使用；本机旧引擎依赖不随新适配器重新分发"})
    } else {
        json!({"name": "go-music-dl / go-music-lib", "version": go_version, "license": "AGPL-3.0", "url": "https://github.com/guohuiyuan/go-music-dl", "note": "随程序分发的官方 Windows 发布二进制；搜索元数据、受控解析、流与歌词均经本机回环 sidecar；源码与许可见 build/go"})
    };
    json_with(
        StatusCode::OK,
        json!({
            "app": "冬冬音乐", "version": APP_VERSION, "build": APP_BUILD, "author": "大冬冬红色帝国",
            "upstream": "https://github.com/guohuiyuan/go-music-dl",
            "engine": "rust", "rust": env!("CARGO_PKG_VERSION"),
            "licenses": [
                {"name": "Rust 核心后端（实验）", "version": env!("CARGO_PKG_VERSION"), "license": "本项目代码", "url": "rust-backend/", "note": "HTTP 入口、静态前端、配置、歌单、范围媒体读取原生实现"},
                {"name": "axum / tokio / hyper", "version": "", "license": "MIT", "url": "https://github.com/tokio-rs/axum", "note": "异步 HTTP 服务与纯 Rust 本机回环代理"},
                {"name": "Python 兼容工作进程", "version": "", "license": "本项目代码", "url": "app.py", "note": "承载在线适配、下载任务、本地库、平台账号与桌面歌词；go 模式不导入 musicdl"},
                online_license
            ],
            "runtime": {
                "engine": "rust", "rust": env!("CARGO_PKG_VERSION"), "python": if state.worker_addr.is_some() { Some("兼容工作进程（可选）") } else { None },
                "onlineEngine": if online_engine.is_empty() { Value::Null } else { json!(online_engine) },
                "onlineEngineLabel": details.as_ref().and_then(|d| d.get("engineLabel")).cloned().unwrap_or(Value::Null),
                "goVersion": if legacy { "" } else { go_version },
                "musicdl": if ready && legacy { Some("2.14.2") } else { None }, "host": format!("127.0.0.1:{}", state.port),
                "port": state.port, "app_dir": state.root.to_string_lossy(), "save_dir": cfg.get("save_dir"),
                "sources": online_sources, "log": state.root.join("runtime").join("app.log").to_string_lossy(),
                "state": state.root.join("runtime").join("state.json").to_string_lossy(), "libCount": 0, "jobs": 0
            },
            "notice": [
                "这是实验性 Rust 后端：静态前端、配置、歌单、本地媒体由 Rust 原生处理。",
                if state.worker_addr.is_none() { "当前以 --no-worker 启动：只提供 Rust 原生本地能力，不包含在线音乐搜索。" } else if legacy { "在线搜索/解析当前处于 musicdl 显式回滚模式，由 Python 兼容进程加载旧引擎。" } else { "在线搜索/解析已改为本机 go-music-dl sidecar：先取元数据，点播或下载时再受控解析；下载任务、账号与桌面歌词由 Python 兼容进程承载。" },
                "所有网络监听仍只绑定 127.0.0.1；原 Python 后端和配置格式保留，可随时切回。"
            ]
        }),
    )
}

pub async fn changelog(State(state): State<AppState>) -> Response {
    let text = match tokio::fs::read_to_string(state.root.join("CHANGELOG.md")).await {
        Ok(s) => s,
        Err(_) => {
            return json_with(
                StatusCode::OK,
                json!({"versions": [], "latest": APP_VERSION, "current": APP_VERSION, "error": "CHANGELOG.md 读不到"}),
            );
        }
    };
    let mut versions: Vec<Value> = Vec::new();
    for raw in text.lines() {
        let line = raw.trim();
        if let Some(head) = line.strip_prefix("## ") {
            let (ver, date) = head.split_once('·').unwrap_or((head, ""));
            versions.push(json!({"version": ver.trim().trim_start_matches(['v', 'V']), "date": date.trim(), "groups": []}));
        } else if let Some(title) = line.strip_prefix("### ") {
            if let Some(cur) = versions.last_mut() {
                cur["groups"]
                    .as_array_mut()
                    .unwrap()
                    .push(json!({"title": title.trim(), "items": []}));
            }
        } else if let Some(item) = line.strip_prefix("- ") {
            if let Some(cur) = versions.last_mut() {
                let group = cur["groups"].as_array_mut().unwrap().last_mut();
                if let Some(group) = group {
                    group["items"]
                        .as_array_mut()
                        .unwrap()
                        .push(Value::String(item.trim().to_string()));
                }
            }
        } else if !line.is_empty() {
            if let Some(cur) = versions.last_mut() {
                let item = cur["groups"]
                    .as_array_mut()
                    .unwrap()
                    .last_mut()
                    .and_then(|g| g["items"].as_array_mut())
                    .and_then(|a| a.last_mut());
                if let Some(Value::String(prev)) = item {
                    prev.push(' ');
                    prev.push_str(line);
                }
            }
        }
    }
    let latest = versions
        .first()
        .and_then(|v| v["version"].as_str())
        .unwrap_or(APP_VERSION);
    json_with(
        StatusCode::OK,
        json!({"versions": versions, "latest": latest, "current": APP_VERSION,
        "path": state.root.join("CHANGELOG.md").to_string_lossy()}),
    )
}

pub async fn assetver(State(state): State<AppState>) -> Response {
    let mut hash = DefaultHasher::new();
    for name in ["index.html", "style.css", "app.js"] {
        name.hash(&mut hash);
        if let Ok(meta) = std::fs::metadata(state.web_dir.join(name)) {
            meta.len().hash(&mut hash);
            if let Ok(time) = meta.modified().and_then(|t| {
                t.duration_since(std::time::UNIX_EPOCH)
                    .map_err(std::io::Error::other)
            }) {
                time.as_nanos().hash(&mut hash);
            }
        }
    }
    let v = hash.finish();
    json_with(
        StatusCode::OK,
        json!({"v": format!("{:012x}", v & 0xffff_ffff_ffff), "app": APP_VERSION}),
    )
}

pub async fn get_config(State(state): State<AppState>) -> Response {
    json_with(StatusCode::OK, state.config.get())
}

pub async fn update_config(
    State(state): State<AppState>,
    Json(body): Json<Map<String, Value>>,
) -> Response {
    let body = Value::Object(body);
    let updated = state.config.update(body.as_object().unwrap());
    // 让仍持有旧设置内存副本的 Python 兼容进程立即同步；原生模式下不存在这一步。
    if let Some(addr) = &state.worker_addr {
        let mut headers = HeaderMap::new();
        headers.insert(
            header::CONTENT_TYPE,
            HeaderValue::from_static("application/json"),
        );
        let bytes = Bytes::from(serde_json::to_vec(&body).unwrap_or_default());
        let _ = proxy::call(addr, Method::POST, "/api/config", &headers, bytes).await;
    }
    json_with(StatusCode::OK, json!({"ok": true, "config": updated}))
}

pub async fn media(
    State(state): State<AppState>,
    Query(q): Query<std::collections::HashMap<String, String>>,
    headers: HeaderMap,
) -> Response {
    let raw = q.get("path").map(String::as_str).unwrap_or("");
    let path = PathBuf::from(raw);
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if !matches!(
        ext.as_str(),
        "png"
            | "jpg"
            | "jpeg"
            | "webp"
            | "gif"
            | "bmp"
            | "avif"
            | "mp4"
            | "webm"
            | "mov"
            | "m4v"
            | "mkv"
    ) {
        return error(StatusCode::BAD_REQUEST, "只发图片/视频文件");
    }
    let Ok(canon) = tokio::fs::canonicalize(&path).await else {
        return error(StatusCode::BAD_REQUEST, "只发图片/视频文件");
    };
    if !tokio::fs::metadata(&canon).await.is_ok_and(|m| m.is_file()) {
        return error(StatusCode::BAD_REQUEST, "只发图片/视频文件");
    }
    let _ = &state;
    serve_file(canon, &headers).await
}

pub async fn weweb(
    State(state): State<AppState>,
    Path((token, rel)): Path<(String, String)>,
    headers: HeaderMap,
) -> Response {
    let Ok(raw) = URL_SAFE_NO_PAD.decode(token.trim_end_matches('=')) else {
        return error(StatusCode::BAD_REQUEST, "网页壁纸路径读不出来");
    };
    let root_text = String::from_utf8_lossy(&raw);
    let Ok(root) = tokio::fs::canonicalize(root_text.as_ref()).await else {
        return error(StatusCode::FORBIDDEN, "这个目录不在 Wallpaper Engine 下");
    };
    if !state
        .we_roots
        .iter()
        .any(|allowed| root.starts_with(allowed))
    {
        return error(StatusCode::FORBIDDEN, "这个目录不在 Wallpaper Engine 下");
    }
    // rel 由 axum 解码。统一成原生分隔符后 canonicalize，任何 .. / 绝对路径越界都会被拦。
    let normalized = rel.replace('/', std::path::MAIN_SEPARATOR_STR);
    let candidate = root.join(normalized);
    let Ok(mut target) = tokio::fs::canonicalize(&candidate).await else {
        return error(StatusCode::NOT_FOUND, "这个文件不给");
    };
    if target.is_dir() {
        target.push("index.html");
    }
    let Ok(target) = tokio::fs::canonicalize(target).await else {
        return error(StatusCode::NOT_FOUND, "这个文件不给");
    };
    if !target.starts_with(&root) {
        return error(StatusCode::FORBIDDEN, "越界了");
    }
    let ext = target
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    const SAFE: &[&str] = &[
        "png", "jpg", "jpeg", "webp", "avif", "bmp", "mp4", "webm", "mov", "m4v", "mkv", "gif",
        "html", "htm", "js", "mjs", "css", "json", "mp3", "ogg", "wav", "m4a", "ttf", "woff",
        "woff2", "glb", "gltf", "bin", "svg", "txt", "xml",
    ];
    if !tokio::fs::metadata(&target)
        .await
        .is_ok_and(|m| m.is_file())
        || !SAFE.contains(&ext.as_str())
    {
        return error(StatusCode::NOT_FOUND, "这个文件不给");
    }
    serve_file(target, &headers).await
}

pub async fn shutdown(State(state): State<AppState>) -> Response {
    let _ = state.shutdown.send(true);
    json_with(StatusCode::OK, json!({"ok": true, "engine": "rust"}))
}
