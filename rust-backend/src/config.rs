use serde_json::{Map, Value, json};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

/// Python 版配置的默认值。Rust 读旧配置时只补缺失项，不改写原有内容；
/// 这样 Python 版和 Rust 版可以共用同一份 config.json，也可以随时退回。
pub fn defaults(root: &Path) -> Value {
    json!({
        "save_dir": root.join("下载").to_string_lossy(),
        "music_sources": ["NeteaseMusicClient", "QQMusicClient", "KugouMusicClient", "KuwoMusicClient", "MiguMusicClient", "QianqianMusicClient"],
        "search_size_per_source": 5,
        "source_subfolder": false,
        "download_concurrency": 3,
        "clients_cfg": {},
        "requests_overrides": {},
        "clients_threadings": {},
        "search_keep_unplayable": true,
        "suspend_to_tray": true,
        "frameless": true,
        "update_check": true,
        "appearance": {
            "accent": 265, "glass": 100, "wave": true, "motion": true,
            "bg_kind": "none", "bg_image": "", "bg_dim": 45, "bg_blur": 0, "bg_fit": "cover",
            "we_mode": "current", "we_pick": "", "viz_on": true, "viz_color": "theme",
            "viz_c1": "#ff5c8a", "viz_c2": "#8b5cf6", "viz_h": 16, "viz_gain": 120, "viz_alpha": 85,
            // 低性能模式：auto=核显或别的应用全屏时自动启用；on/off=用户明确选择。
            "low_perf": "auto"
        }
    })
}

fn resolve_save_dir(root: &Path, raw: &str) -> PathBuf {
    let s = raw.trim();
    let p = Path::new(if s.is_empty() { "下载" } else { s });
    if !p.is_absolute() {
        return root.join(p);
    }
    if p.is_dir() || p.parent().is_some_and(|parent| parent.is_dir()) {
        p.to_path_buf()
    } else {
        root.join("下载")
    }
}

pub struct ConfigStore {
    pub root: PathBuf,
    pub path: PathBuf,
    value: Mutex<Value>,
}

impl ConfigStore {
    pub fn open(root: &Path) -> Self {
        let path = root.join("config.json");
        let mut cfg = defaults(root);
        if let Ok(raw) = fs::read(&path) {
            let text = String::from_utf8_lossy(&raw);
            let text = text.trim_start_matches('\u{feff}');
            if let Ok(Value::Object(data)) = serde_json::from_str::<Value>(text) {
                let base = cfg.as_object_mut().expect("default config is an object");
                for (key, val) in data {
                    // 三张映射表和 appearance 做浅合并；其余沿用 Python 版“整个值替换”。
                    if matches!(
                        key.as_str(),
                        "clients_cfg" | "requests_overrides" | "clients_threadings" | "appearance"
                    ) {
                        if let (Some(Value::Object(dst)), Value::Object(src)) =
                            (base.get_mut(&key), &val)
                        {
                            for (k, v) in src {
                                dst.insert(k.clone(), v.clone());
                            }
                            continue;
                        }
                    }
                    base.insert(key, val);
                }
            }
        }
        let raw_dir = cfg
            .get("save_dir")
            .and_then(Value::as_str)
            .unwrap_or("下载")
            .to_string();
        let dir = resolve_save_dir(root, &raw_dir);
        cfg["save_dir"] = Value::String(dir.to_string_lossy().into_owned());
        let _ = fs::create_dir_all(root.join("runtime"));
        let _ = fs::create_dir_all(&dir);
        Self {
            root: root.to_path_buf(),
            path,
            value: Mutex::new(cfg),
        }
    }

    pub fn get(&self) -> Value {
        self.value.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    pub fn save_dir(&self) -> String {
        self.value
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get("save_dir")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string()
    }

    fn persist(&self, cfg: &Value) {
        let text = serde_json::to_string_pretty(cfg).unwrap_or_else(|_| "{}".into());
        let tmp = self.path.with_extension("json.rust-tmp");
        if fs::write(&tmp, text).is_ok() {
            let _ = fs::rename(&tmp, &self.path);
        }
    }

    /// 对应 app.py 的 POST /api/config：只接受白名单字段，appearance 按键合并。
    pub fn update(&self, body: &Map<String, Value>) -> Value {
        let mut guard = self.value.lock().unwrap_or_else(|e| e.into_inner());
        for key in [
            "save_dir",
            "source_subfolder",
            "search_size_per_source",
            "download_concurrency",
            "music_sources",
            "suspend_to_tray",
            "frameless",
            "update_check",
        ] {
            let Some(v) = body.get(key) else { continue };
            let next = if matches!(key, "suspend_to_tray" | "frameless" | "update_check") {
                Value::Bool(v.as_bool().unwrap_or(false))
            } else {
                v.clone()
            };
            guard[key] = next;
        }
        if let Some(Value::Object(incoming)) = body.get("appearance") {
            let appearance = guard
                .as_object_mut()
                .unwrap()
                .entry("appearance")
                .or_insert_with(|| Value::Object(Map::new()));
            if let Value::Object(dst) = appearance {
                for (k, v) in incoming {
                    dst.insert(k.clone(), v.clone());
                }
            } else {
                *appearance = Value::Object(incoming.clone());
            }
        }
        let raw_dir = guard
            .get("save_dir")
            .and_then(Value::as_str)
            .unwrap_or("下载")
            .to_string();
        let dir = resolve_save_dir(&self.root, &raw_dir);
        guard["save_dir"] = Value::String(dir.to_string_lossy().into_owned());
        let _ = fs::create_dir_all(&dir);
        self.persist(&guard);
        guard.clone()
    }

    pub fn appearance(&self) -> Map<String, Value> {
        self.value
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get("appearance")
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default()
    }
}
