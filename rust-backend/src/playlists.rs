//! 与 Python 版 runtime/playlists.json 共用数据的原生歌单实现。
//! 读写格式、去重键、响应字段与 app.py 的 pl_* 函数保持一致，Python 版可随时接管。
use crate::AppState;
use crate::http_util::{error, json_with, percent_encode};
use axum::Json;
use axum::extract::{Query, State};
use axum::http::{StatusCode, header};
use axum::response::{IntoResponse, Response};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

const LIKED: &str = "liked";
const MAX_LIST: usize = 5000;
const MAX_TOTAL: usize = 20000;

#[derive(Clone, Serialize, Deserialize)]
pub struct PlData {
    #[serde(default = "one")]
    pub version: u8,
    #[serde(default)]
    pub liked: Vec<Value>,
    #[serde(default)]
    pub lists: Vec<Value>,
    #[serde(default)]
    pub pseq: u64,
}

fn one() -> u8 {
    1
}

impl Default for PlData {
    fn default() -> Self {
        Self {
            version: 1,
            liked: Vec::new(),
            lists: Vec::new(),
            pseq: 0,
        }
    }
}

pub struct PlaylistStore {
    path: PathBuf,
    data: Mutex<PlData>,
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

impl PlaylistStore {
    pub fn open(path: &Path) -> Self {
        let mut data = fs::read(path)
            .ok()
            .and_then(|raw| {
                let text = String::from_utf8_lossy(&raw);
                serde_json::from_str::<PlData>(text.trim_start_matches('\u{feff}')).ok()
            })
            .unwrap_or_default();
        data.version = 1;
        // 老版本可能用 pseq 或 _seq；直接扫描已有 pN，保证新 id 不撞号。
        for l in &data.lists {
            if let Some(n) = l
                .get("id")
                .and_then(Value::as_str)
                .and_then(|id| id.strip_prefix('p'))
                .and_then(|n| n.parse::<u64>().ok())
            {
                data.pseq = data.pseq.max(n);
            }
        }
        Self {
            path: path.to_path_buf(),
            data: Mutex::new(data),
        }
    }

    fn persist(&self, data: &PlData) -> std::io::Result<()> {
        if let Some(parent) = self.path.parent() {
            fs::create_dir_all(parent)?;
        }
        let tmp = PathBuf::from(format!("{}.tmp", self.path.display()));
        fs::write(&tmp, serde_json::to_vec(data).unwrap_or_default())?;
        if self.path.exists() {
            let _ = fs::copy(&self.path, format!("{}.bak", self.path.display()));
        }
        fs::rename(tmp, &self.path)
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, PlData> {
        self.data.lock().unwrap_or_else(|e| e.into_inner())
    }
}

fn clean(v: Option<&Value>) -> String {
    let s = match v {
        None | Some(Value::Null) => return String::new(),
        Some(Value::String(s)) => s.trim().to_string(),
        Some(Value::Bool(true)) => "True".into(),
        Some(Value::Bool(false)) => "False".into(),
        Some(Value::Number(n)) => n.to_string(),
        Some(other) => other.to_string(),
    };
    let upper = s.to_ascii_uppercase();
    if matches!(upper.as_str(), "NULL" | "NONE" | "NAN" | "UNDEFINED") {
        String::new()
    } else {
        s
    }
}

fn norm_name(s: &str) -> String {
    s.chars()
        .filter(|c| !c.is_whitespace() && !"-_()（）[]【】·.,，、!！?？'\"“”‘’".contains(*c))
        .collect::<String>()
        .to_lowercase()
}

fn main_singer(s: &str) -> String {
    let low = s.to_lowercase();
    let mut cut = low.len();
    for (i, ch) in low.char_indices() {
        if "、,，/&;；".contains(ch) {
            cut = cut.min(i);
        }
    }
    for marker in ["feat.", "feat", "ft.", "with "] {
        if let Some(i) = low.find(marker) {
            cut = cut.min(i);
        }
    }
    norm_name(&low[..cut])
}

fn as_i64(v: Option<&Value>) -> i64 {
    match v {
        Some(Value::Number(n)) => n
            .as_i64()
            .or_else(|| n.as_f64().map(|f| f as i64))
            .unwrap_or(0),
        Some(Value::String(s)) => s.trim().parse::<i64>().unwrap_or(0),
        Some(Value::Bool(b)) => i64::from(*b),
        _ => 0,
    }
}

/// 对应 pl_song：把前端的一首歌收成稳定收藏记录。
pub fn song_record(v: &Value) -> Option<Value> {
    let obj = v.as_object()?;
    let name = clean(obj.get("name").or_else(|| obj.get("title")));
    if name.is_empty() {
        return None;
    }
    let singer = clean(obj.get("singer").or_else(|| obj.get("artist")));
    let mut cover = clean(obj.get("cover"));
    if cover.starts_with('/') {
        cover.clear();
    }
    Some(json!({
        "k": format!("{}|{}", norm_name(&name), main_singer(&singer)),
        "name": name,
        "singer": if singer.is_empty() { "未知歌手".to_string() } else { singer },
        "album": clean(obj.get("album")),
        "sourceLabel": clean(obj.get("sourceLabel").or_else(|| obj.get("source"))),
        "durationS": as_i64(obj.get("durationS")),
        "cover": cover,
        "localId": clean(obj.get("localId")),
        "ext": clean(obj.get("ext")),
        "lossless": obj.get("lossless").and_then(Value::as_bool).unwrap_or(false)
    }))
}

fn cover_url(song: &Value) -> String {
    let cover = clean(song.get("cover"));
    let local = clean(song.get("localId"));
    if cover.starts_with("http") {
        format!("/api/img?u={}", percent_encode(&cover))
    } else if !local.is_empty() {
        format!("/api/coverfile?id={}", percent_encode(&local))
    } else {
        String::new()
    }
}

fn publish(song: &Value) -> Value {
    let mut song = song.clone();
    let duration = as_i64(song.get("durationS")).max(0);
    let url = cover_url(&song);
    if let Some(obj) = song.as_object_mut() {
        obj.insert("coverUrl".into(), Value::String(url));
        obj.insert(
            "durText".into(),
            Value::String(format!("{}:{:02}", duration / 60, duration % 60)),
        );
    }
    song
}

fn list<'a>(data: &'a PlData, id: &str) -> Option<&'a Vec<Value>> {
    if id == LIKED {
        return Some(&data.liked);
    }
    data.lists
        .iter()
        .find(|l| l.get("id").and_then(Value::as_str) == Some(id))
        .and_then(|l| l.get("songs").and_then(Value::as_array))
}

fn list_mut<'a>(data: &'a mut PlData, id: &str) -> Option<&'a mut Vec<Value>> {
    if id == LIKED {
        return Some(&mut data.liked);
    }
    data.lists
        .iter_mut()
        .find(|l| l.get("id").and_then(Value::as_str) == Some(id))
        .map(|l| {
            l.as_object_mut()
                .unwrap()
                .entry("songs")
                .or_insert_with(|| json!([]))
        })
        .and_then(Value::as_array_mut)
}

fn total(data: &PlData) -> usize {
    data.liked.len()
        + data
            .lists
            .iter()
            .map(|l| l.get("songs").and_then(Value::as_array).map_or(0, Vec::len))
            .sum::<usize>()
}

fn next_id(data: &mut PlData) -> String {
    let taken: HashSet<String> = data
        .lists
        .iter()
        .filter_map(|l| l.get("id").and_then(Value::as_str).map(str::to_owned))
        .collect();
    for _ in 0..10000 {
        data.pseq += 1;
        let id = format!("p{}", data.pseq);
        if !taken.contains(&id) {
            return id;
        }
    }
    format!("p{}", now())
}

fn add_songs(data: &mut PlData, lid: &str, records: &[Value], top: bool) -> usize {
    let mut total_count = total(data);
    let Some(songs) = list_mut(data, lid) else {
        return 0;
    };
    let mut have: HashSet<String> = songs
        .iter()
        .filter_map(|s| s.get("k").and_then(Value::as_str).map(str::to_owned))
        .collect();
    let mut added = 0;
    let mut count = songs.len();
    for record in records {
        let Some(key) = record.get("k").and_then(Value::as_str) else {
            continue;
        };
        if have.contains(key) {
            continue;
        }
        // Python 版的 pl_total 是现算的；每加一条同步增加总量即可得到相同上限行为。
        if count >= MAX_LIST || total_count >= MAX_TOTAL {
            break;
        }
        let mut rec = record.clone();
        rec["addedAt"] = json!(now());
        if top {
            songs.insert(0, rec);
        } else {
            songs.push(rec);
        }
        have.insert(key.to_owned());
        count += 1;
        total_count += 1;
        added += 1;
    }
    added
}

fn clean_name(v: Option<&Value>, fallback: &str) -> String {
    let s = clean(v);
    if s.is_empty() {
        fallback.to_string()
    } else {
        s.chars().take(40).collect()
    }
}

pub async fn overview(State(state): State<AppState>) -> Response {
    let pl = state.playlists.lock();
    let mut lists = vec![json!({
        "id": LIKED, "name": "我喜欢的音乐", "builtin": true, "n": pl.liked.len(),
        "coverUrl": pl.liked.first().map(publish).map(|s| s["coverUrl"].clone()).unwrap_or_else(|| json!("")),
        "createdAt": 0
    })];
    for entry in &pl.lists {
        let songs = entry
            .get("songs")
            .and_then(Value::as_array)
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        lists.push(json!({
            "id": entry.get("id").cloned().unwrap_or(Value::Null),
            "name": entry.get("name").and_then(Value::as_str).filter(|s| !s.is_empty()).unwrap_or("未命名歌单"),
            "n": songs.len(),
            "createdAt": entry.get("createdAt").and_then(Value::as_i64).unwrap_or(0),
            "coverUrl": songs.first().map(publish).map(|s| s["coverUrl"].clone()).unwrap_or_else(|| json!(""))
        }));
    }
    let liked_keys: Vec<_> = pl
        .liked
        .iter()
        .filter_map(|s| s.get("k").filter(|v| v.is_string()).cloned())
        .collect();
    json_with(
        StatusCode::OK,
        json!({
            "ok": true, "lists": lists, "likedKeys": liked_keys, "total": total(&pl),
            "likedCount": pl.liked.len(), "path": state.playlists.path
        }),
    )
}

pub async fn songs(
    State(state): State<AppState>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    let id = q.get("listId").map(String::as_str).unwrap_or(LIKED);
    let offset = q
        .get("offset")
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(0);
    let limit = q
        .get("limit")
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(200)
        .clamp(1, 1000);
    let pl = state.playlists.lock();
    let Some(plist) = list(&pl, id) else {
        return error(StatusCode::NOT_FOUND, "没有这张歌单");
    };
    let published: Vec<Value> = plist.iter().skip(offset).take(limit).map(publish).collect();
    let (name, builtin) = if id == LIKED {
        ("我喜欢的音乐".to_string(), true)
    } else {
        let entry = pl
            .lists
            .iter()
            .find(|l| l.get("id").and_then(Value::as_str) == Some(id));
        (
            entry
                .and_then(|l| l.get("name"))
                .and_then(Value::as_str)
                .unwrap_or("未命名歌单")
                .to_string(),
            false,
        )
    };
    json_with(
        StatusCode::OK,
        json!({
            "ok": true, "id": id, "name": name, "builtin": builtin, "songs": published,
            "total": plist.len(), "offset": offset, "limit": limit
        }),
    )
}

fn m3u(songs: &[Value]) -> String {
    let mut out = String::from("#EXTM3U\n");
    for s in songs {
        let dur = as_i64(s.get("durationS")).max(0);
        let singer = clean(s.get("singer"));
        let name = clean(s.get("name"));
        out.push_str(&format!("#EXTINF:{dur},{singer} - {name}\n"));
        if let Some(album) = s
            .get("album")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        {
            out.push_str(&format!("#EXTALB:{album}\n"));
        }
        if let Some(cover) = s
            .get("cover")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        {
            out.push_str(&format!("#EXTIMG:{cover}\n"));
        }
    }
    out
}

pub async fn export(
    State(state): State<AppState>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    let id = q.get("listId").map(String::as_str).unwrap_or(LIKED);
    let format = q
        .get("fmt")
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_else(|| "json".into());
    let pl = state.playlists.lock();
    let Some(plist) = list(&pl, id) else {
        return error(StatusCode::NOT_FOUND, "没有这张歌单");
    };
    let name = if id == LIKED {
        "我喜欢的音乐".to_string()
    } else {
        pl.lists
            .iter()
            .find(|l| l.get("id").and_then(Value::as_str) == Some(id))
            .and_then(|l| l.get("name"))
            .and_then(Value::as_str)
            .unwrap_or("playlist")
            .to_string()
    };
    let (text, filename, ctype) = if matches!(format.as_str(), "m3u" | "m3u8") {
        (
            m3u(plist),
            format!("{name}.m3u8"),
            "audio/x-mpegurl; charset=utf-8",
        )
    } else {
        (
            serde_json::to_string_pretty(&json!({"version": 1, "name": name, "songs": plist}))
                .unwrap_or_else(|_| "{}".into()),
            format!("{name}.json"),
            "application/json; charset=utf-8",
        )
    };
    (
        [
            (header::CONTENT_TYPE, ctype.to_string()),
            (
                header::CONTENT_DISPOSITION,
                format!("attachment; filename=\"{}\"", percent_encode(&filename)),
            ),
            (header::CACHE_CONTROL, "no-store".into()),
        ],
        text,
    )
        .into_response()
}

pub async fn new_list(State(state): State<AppState>, Json(body): Json<Value>) -> Response {
    let name = clean_name(body.get("name"), "新歌单");
    let mut pl = state.playlists.lock();
    if pl.lists.len() >= 200 {
        return error(StatusCode::BAD_REQUEST, "歌单太多了（上限 200 张）");
    }
    let id = next_id(&mut pl);
    pl.lists
        .push(json!({"id": id, "name": name, "createdAt": now(), "songs": []}));
    if let Err(e) = state.playlists.persist(&pl) {
        return error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("保存歌单失败: {e}"),
        );
    }
    json_with(
        StatusCode::OK,
        json!({"ok": true, "list": {"id": id, "name": name, "n": 0}}),
    )
}

pub async fn rename(State(state): State<AppState>, Json(body): Json<Value>) -> Response {
    let id = body
        .get("listId")
        .map(|v| clean(Some(v)))
        .unwrap_or_default();
    if id == LIKED {
        return error(StatusCode::BAD_REQUEST, "「我喜欢的音乐」不能改名");
    }
    let name = clean(body.get("name"));
    if name.is_empty() {
        return error(StatusCode::BAD_REQUEST, "名字不能空");
    }
    let name: String = name.chars().take(40).collect();
    let mut pl = state.playlists.lock();
    let Some(entry) = pl
        .lists
        .iter_mut()
        .find(|l| l.get("id").and_then(Value::as_str) == Some(&id))
    else {
        return error(StatusCode::NOT_FOUND, "没有这张歌单");
    };
    entry["name"] = Value::String(name.clone());
    if let Err(e) = state.playlists.persist(&pl) {
        return error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("保存歌单失败: {e}"),
        );
    }
    json_with(StatusCode::OK, json!({"ok": true, "name": name}))
}

pub async fn delete(State(state): State<AppState>, Json(body): Json<Value>) -> Response {
    let id = body
        .get("listId")
        .map(|v| clean(Some(v)))
        .unwrap_or_default();
    if id == LIKED {
        return error(
            StatusCode::BAD_REQUEST,
            "「我喜欢的音乐」不能删（取消喜欢就没了）",
        );
    }
    let mut pl = state.playlists.lock();
    let before = pl.lists.len();
    pl.lists
        .retain(|l| l.get("id").and_then(Value::as_str) != Some(&id));
    if pl.lists.len() == before {
        return error(StatusCode::NOT_FOUND, "没有这张歌单");
    }
    if let Err(e) = state.playlists.persist(&pl) {
        return error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("保存歌单失败: {e}"),
        );
    }
    json_with(StatusCode::OK, json!({"ok": true, "deleted": id}))
}

pub async fn like(State(state): State<AppState>, Json(body): Json<Value>) -> Response {
    let Some(song) = body.get("song").and_then(song_record) else {
        return error(StatusCode::BAD_REQUEST, "这首歌没有歌名，收不了");
    };
    let on = body.get("on").and_then(Value::as_bool).unwrap_or(true);
    let top = body.get("top").and_then(Value::as_bool).unwrap_or(false);
    let mut pl = state.playlists.lock();
    let added = if on {
        add_songs(&mut pl, LIKED, &[song], top) as i64
    } else {
        let key = song.get("k").and_then(Value::as_str).unwrap_or("");
        let before = pl.liked.len();
        pl.liked
            .retain(|s| s.get("k").and_then(Value::as_str) != Some(key));
        pl.liked.len() as i64 - before as i64
    };
    let n = pl.liked.len();
    if let Err(e) = state.playlists.persist(&pl) {
        return error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("保存歌单失败: {e}"),
        );
    }
    if on && added == 0 {
        return json_with(
            StatusCode::OK,
            json!({"ok": true, "on": true, "added": 0, "likedCount": n, "dupe": true}),
        );
    }
    json_with(
        StatusCode::OK,
        json!({"ok": true, "on": on, "added": added, "likedCount": n}),
    )
}

pub async fn add_remove(State(state): State<AppState>, Json(body): Json<Value>) -> Response {
    // 由调用方的独立路由封装传入 removing 标志，见下方 add / remove。
    add_remove_impl(state, body, false).await
}

async fn add_remove_impl(state: AppState, body: Value, removing: bool) -> Response {
    let mut ids: Vec<String> = body
        .get("listIds")
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .map(|v| clean(Some(v)))
                .filter(|s| !s.is_empty())
                .collect()
        })
        .unwrap_or_default();
    if ids.is_empty() {
        if let Some(v) = body.get("listId") {
            let s = clean(Some(v));
            if !s.is_empty() {
                ids.push(s);
            }
        }
    }
    if ids.is_empty() {
        return error(StatusCode::BAD_REQUEST, "没指定歌单");
    }
    let records: Vec<Value> = body
        .get("songs")
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(song_record).collect())
        .unwrap_or_default();
    if records.is_empty() {
        return error(StatusCode::BAD_REQUEST, "没有要处理的歌");
    }
    let keys: HashSet<String> = if removing {
        records
            .iter()
            .filter_map(|r| r.get("k").and_then(Value::as_str).map(str::to_owned))
            .collect()
    } else {
        HashSet::new()
    };
    let mut pl = state.playlists.lock();
    let mut done = Vec::new();
    let mut missed = Vec::new();
    for id in ids {
        if list(&pl, &id).is_none() {
            missed.push(id);
            continue;
        }
        if removing {
            let songs = list_mut(&mut pl, &id).unwrap();
            let before = songs.len();
            songs.retain(|s| {
                !s.get("k")
                    .and_then(Value::as_str)
                    .is_some_and(|k| keys.contains(k))
            });
            done.push(json!({"id": id, "removed": before - songs.len()}));
        } else {
            let added = add_songs(&mut pl, &id, &records, false);
            done.push(json!({"id": id, "added": added}));
        }
    }
    if let Err(e) = state.playlists.persist(&pl) {
        return error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("保存歌单失败: {e}"),
        );
    }
    json_with(
        StatusCode::OK,
        json!({"ok": true, "result": done, "missed": missed}),
    )
}

pub async fn remove(State(state): State<AppState>, Json(body): Json<Value>) -> Response {
    add_remove_impl(state, body, true).await
}

pub async fn reorder(State(state): State<AppState>, Json(body): Json<Value>) -> Response {
    let id = body
        .get("listId")
        .map(|v| clean(Some(v)))
        .unwrap_or_default();
    let mut pl = state.playlists.lock();
    if list(&pl, &id).is_none() {
        return error(StatusCode::NOT_FOUND, "没有这张歌单");
    }
    let songs = list_mut(&mut pl, &id).unwrap();
    if let Some(keys) = body
        .get("keys")
        .and_then(Value::as_array)
        .filter(|a| !a.is_empty())
    {
        let order: HashMap<String, usize> = keys
            .iter()
            .enumerate()
            .map(|(i, k)| (clean(Some(k)), i))
            .collect();
        songs.sort_by_key(|s| order.get(&clean(s.get("k"))).copied().unwrap_or(1_000_000));
    } else {
        let Some(from) = body
            .get("from")
            .and_then(|v| as_i64(Some(v)).try_into().ok())
        else {
            return error(StatusCode::BAD_REQUEST, "位置不对");
        };
        let to = as_i64(body.get("to"));
        if from >= songs.len() {
            return error(StatusCode::BAD_REQUEST, "位置不对");
        }
        let to = to.clamp(0, songs.len().saturating_sub(1) as i64) as usize;
        let item = songs.remove(from);
        songs.insert(to, item);
    }
    let n = songs.len();
    if let Err(e) = state.playlists.persist(&pl) {
        return error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("保存歌单失败: {e}"),
        );
    }
    json_with(StatusCode::OK, json!({"ok": true, "n": n}))
}

fn parse_import(text: &str, format: &str) -> Vec<Value> {
    let text = text.trim();
    let mut songs = Vec::new();
    if text.starts_with('{') || text.starts_with('[') || format.contains("json") {
        let Ok(data) = serde_json::from_str::<Value>(text) else {
            return songs;
        };
        let raw: Vec<Value> = if let Some(obj) = data.as_object() {
            obj.get("songs")
                .or_else(|| obj.get("liked"))
                .or_else(|| {
                    obj.get("lists")
                        .and_then(Value::as_array)
                        .and_then(|a| a.first())
                        .and_then(|l| l.get("songs"))
                })
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default()
        } else {
            data.as_array().cloned().unwrap_or_default()
        };
        for item in &raw {
            if let Some(rec) = song_record(item) {
                songs.push(rec);
            }
        }
        return songs;
    }
    for line in text.lines().map(str::trim) {
        if !line.to_uppercase().starts_with("#EXTINF:") {
            continue;
        }
        let body = &line[8..];
        let (dur, title) = body.split_once(',').unwrap_or(("0", body));
        let (artist, name) = title.split_once(" - ").unwrap_or(("", title));
        if let Some(rec) = song_record(
            &json!({"name": if name.is_empty() { title } else { name }, "singer": artist, "durationS": dur}),
        ) {
            songs.push(rec);
        }
    }
    songs
}

pub async fn import(State(state): State<AppState>, Json(body): Json<Value>) -> Response {
    let text = body.get("text").and_then(Value::as_str).unwrap_or("");
    let format = body.get("fmt").and_then(Value::as_str).unwrap_or("");
    let songs = parse_import(text, format);
    if songs.is_empty() {
        return error(
            StatusCode::BAD_REQUEST,
            "没解析出歌来（支持本程序导出的 JSON 和 m3u/m3u8）",
        );
    }
    let parsed = songs.len();
    let mut pl = state.playlists.lock();
    let target = body
        .get("listId")
        .map(|v| clean(Some(v)))
        .unwrap_or_default();
    if !target.is_empty() && target != LIKED && list(&pl, &target).is_some() {
        let added = add_songs(&mut pl, &target, &songs, false);
        if let Err(e) = state.playlists.persist(&pl) {
            return error(
                StatusCode::INTERNAL_SERVER_ERROR,
                format!("保存歌单失败: {e}"),
            );
        }
        return json_with(
            StatusCode::OK,
            json!({"ok": true, "listId": target, "added": added, "parsed": parsed, "merged": true}),
        );
    }
    let name = clean_name(
        body.get("name").or_else(|| body.get("filename")),
        "导入歌单",
    );
    let id = next_id(&mut pl);
    pl.lists
        .push(json!({"id": id, "name": name, "createdAt": now(), "songs": []}));
    let added = add_songs(&mut pl, &id, &songs, false);
    if let Err(e) = state.playlists.persist(&pl) {
        return error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("保存歌单失败: {e}"),
        );
    }
    json_with(
        StatusCode::OK,
        json!({"ok": true, "listId": id, "added": added, "parsed": parsed}),
    )
}
