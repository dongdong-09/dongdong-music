# Haze 0.3.0（随冬冬音乐分发）

`haze.dll` 是 [Haze](https://github.com/spectrvm1337/Haze-blur) 0.3.0 的 FFI 构建，用于在独立透明宿主窗内通过 Windows.UI.Composition 绘制圆角实时模糊与染色。

- 上游作者：spectrvm1337；许可证：MIT，见同目录 `LICENSE`。
- 源码包：crates.io 的 `haze` 0.3.0。
- 构建配置：Rust stable，Windows GNU 工具链，`cargo build --release --features ffi --no-default-features`。
- 本目录的 DLL 未改动上游源码。桌面歌词只使用 `haze_attach`、`haze_set_style`、`haze_detach`；宿主窗创建、层级、主题染色、移动与重绘由 `desktop_lyrics.py` 管理。
