//! 仅用于尚未迁走的旧能力（musicdl 搜索/下载、各平台账号、桌面歌词等）。
//! 只连接本机回环上的 Python 兼容工作进程，不访问公网；公网调用仍由旧进程完成。
use crate::AppState;
use crate::http_util::error;
use axum::body::Body;
use axum::http::{HeaderMap, HeaderName, Method, Request, StatusCode};
use axum::response::Response;
use http_body_util::{BodyExt, Full};
use hyper::body::Bytes;
use hyper_util::rt::TokioIo;
use std::time::Duration;
use tokio::net::TcpStream;

fn is_hop_by_hop(name: &HeaderName) -> bool {
    matches!(
        name.as_str(),
        "connection"
            | "keep-alive"
            | "proxy-authenticate"
            | "proxy-authorization"
            | "proxy-connection"
            | "te"
            | "trailer"
            | "transfer-encoding"
            | "upgrade"
            | "host"
    )
}

pub async fn call(
    addr: &str,
    method: Method,
    path: &str,
    headers: &HeaderMap,
    body: Bytes,
) -> Result<Response<Body>, String> {
    let stream = tokio::time::timeout(Duration::from_secs(3), TcpStream::connect(addr))
        .await
        .map_err(|_| "兼容工作进程连接超时".to_string())?
        .map_err(|e| format!("兼容工作进程未连接: {e}"))?;
    let _ = stream.set_nodelay(true);
    let io = TokioIo::new(stream);
    let (mut sender, conn) = hyper::client::conn::http1::handshake(io)
        .await
        .map_err(|e| e.to_string())?;
    tokio::spawn(async move {
        let _ = conn.await;
    });
    let mut builder = Request::builder()
        .method(method)
        .uri(path)
        .header("host", addr);
    for (name, value) in headers {
        if is_hop_by_hop(name) || name.as_str() == "content-length" {
            continue;
        }
        builder = builder.header(name, value);
    }
    let request = builder.body(Full::new(body)).map_err(|e| e.to_string())?;
    let response = sender
        .send_request(request)
        .await
        .map_err(|e| format!("兼容工作进程请求失败: {e}"))?;
    let status = response.status();
    let headers = response.headers().clone();
    let mut out = Response::builder().status(status);
    for (name, value) in &headers {
        if is_hop_by_hop(name) {
            continue;
        }
        out = out.header(name, value);
    }
    out.body(Body::from_stream(response.into_body().into_data_stream()))
        .map_err(|e| e.to_string())
}

pub async fn ping(addr: &str) -> bool {
    // connect 超时不等于“收到响应”的超时：工作进程可能接受连接后尚未就绪或卡住。
    // 就绪探测必须有整体上限，否则 worker_state 永远停在 0，前端一直显示启动中。
    matches!(
        tokio::time::timeout(
            Duration::from_millis(500),
            call(addr, Method::GET, "/api/health", &HeaderMap::new(), Bytes::new()),
        )
        .await,
        Ok(Ok(r)) if r.status() == StatusCode::OK
    )
}

/// Rust 路由没有接管的请求统一落到这里，保持原前端对旧能力的兼容。
pub async fn forward(
    axum::extract::State(state): axum::extract::State<AppState>,
    request: Request<Body>,
) -> Response {
    let Some(addr) = state.worker_addr.clone() else {
        return error(
            StatusCode::SERVICE_UNAVAILABLE,
            "此接口需要旧音源能力；当前是 --no-worker 独立核心。去掉该参数并提供 Python 即可启用兼容工作进程。",
        );
    };
    let (parts, body) = request.into_parts();
    let path = parts
        .uri
        .path_and_query()
        .map(|p| p.as_str())
        .unwrap_or("/")
        .to_string();
    let body = match body.collect().await {
        Ok(collected) => collected.to_bytes(),
        Err(e) => return error(StatusCode::BAD_REQUEST, format!("读取请求体失败: {e}")),
    };
    match call(&addr, parts.method, &path, &parts.headers, body).await {
        Ok(response) => response,
        Err(e) => error(StatusCode::BAD_GATEWAY, e),
    }
}
