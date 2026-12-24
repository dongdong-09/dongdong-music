# 冬冬音乐 · Rust 主后端（0.1.0）

这是**本机当前默认运行的后端**，不是仅停在实验目录里的原型。2026-12-20 已完成切换：桌面快捷方式和根目录启动脚本启动它，原 Python 公开入口与打包版已移除，不再保留可切回的旧运行副本。

Rust 接管公开 HTTP 入口、静态页面、本地配置/歌单/媒体热路径、窗口启动、托盘宿主及退出回收。**没有把整个 Python 项目重写为纯 Rust**：在线音源/下载/账号/桌面歌词等旧能力仍由 Rust 自己拉起的隐藏 Python 兼容工作进程承载。`app.py` 现在只是内部依赖；系统安装的 Python 也没有被卸载。

> **v1.5.3（2026-12-22）歌曲封面身份与队列恢复 + QQ 音乐会员身份识别**：Rust 仅同步公开版本号为 `1.5.3`，入口、转发与进程生命周期不变；封面修订号/缓存策略和旧队列迁移在 Python 与 Web 中完成，QQ 会员实时查询、缓存/失败边界、账号卡片与登录标签、日志脱敏在 Python 中完成。本次重建的 1,691,136 字节 GUI 入口 SHA-256 为 `5AC97AC0A0A6F7144761D3C69EE5743F9CCBBCC5F9EB5F11838970B871CDBF46`。下方记录保留为历史。
>
> **v1.5.2（2026-12-22）平台音乐原生点歌**：Rust 仅同步公开版本号为 `1.5.2`，入口、转发与进程生命周期不变；原生播放引用校验、官方引擎直连取流和前端回传在 Python 与 Web 中完成。本次重建的 1,691,136 字节 GUI 入口 SHA-256 为 `3C51CF638972326F3F5759EF117A6768C336FADA721D84AD9A99B40C07991255`。下方 v1.5.1 与更早记录保留为历史。
>
> **v1.5.1（2026-12-22）酷狗官方登录与云歌单兼容**：Rust 仍只负责入口、窗口/托盘、本地 API 和 Python 工作进程生命周期，会员优先与酷狗账号适配都在 Python 及官方 sidecar 中。`src/web.rs` 的公开版本更新为 `1.5.1`，构建日期沿用 `2026-12-22`；本次重建的 1,691,136 字节 GUI 入口 SHA-256 为 `2613732FC3882A638C95D8892D3C83FA1C3A3B044954E62BB90C77FFD8812528`。登录使用单独的官方引擎 sidecar（`--desktop --no-browser`），由 Python 管理并随主进程退出；Rust 的公开端口和静态前端契约不变。下方 v1.5.0 记录保留为历史。
>
> **v1.5.0（2026-12-22）版本标识同步**：会员音源优先逻辑在 Python 兼容进程和官方 sidecar 中，Rust 的请求转发与生命周期职责未变。本次同步 `src/web.rs` 的版本/构建日期为 `1.5.0 / 2026-12-22`，让公开 `/api/health`、`/api/about` 与更新检查不再显示旧的 `1.4.2`；重建后的 GUI 入口为 **1,691,136 字节**，SHA-256 `D3D37F20B0C04E07F2E2366572AC940776B7B91BAC42DE2AFA7200783A1BCD49`。历史数字保留为当时记录。

> **v1.4.2（2026-12-21）补充**：Rust 入口与上述生命周期职责不变；隐藏 Python 兼容进程的在线搜索/解析已默认改接本机回环 `go-music-lib` / 官方 go-music-dl v1.1.11 sidecar，默认不再导入旧 `musicdl`。`/api/health` 的 `engine:"rust"` 仍表示公开入口，新增 `onlineEngine:"go-music-lib"`、`goVersion`、13 个在线源及 `backend` 状态；`/api/about` 同步列出实际 go 版本、AGPL-3.0 许可与回滚说明。完整返回结构及实测边界以根目录 README / CHANGELOG 为准，下文部分历史性能记录是 1.4.2 的基线。

> **v1.4.2 窗口外壳升级**：公开入口和 Rust 二进制不变。窗口仍由 Python 宿主通过 Chromium 内核浏览器的 `--app` 与 `--user-data-dir=<项目>\runtime\chromium-profile` 启动，默认选 Google Chrome，真正独立的 Chromium 优先，Edge 仅作兼容回退；`/api/tray` 新增 `browser / browserPath / browserProfile` 便于核对实际引擎。窗口仍有原来的托盘隐藏、叫回和原生关窗保护。下文提到的 Edge 窗口截图、进程和验收数字是改造前的历史记录。

## 已交付

- 原生 Rust 后端源码：[rust-backend/src](src/)，约 2,000 行（含格式化换行）；依赖 axum / tokio / hyper / serde 等纯 Rust crate 与 Windows 自带 Job API，无 C/TLS 交叉编译依赖。
- 默认主程序：[build/rust/dd-music-rs.exe](../build/rust/dd-music-rs.exe)。v1.4.2 重建为 **1,670,144 字节**，SHA-256 `F239F4591D2965F505EDD403E141B36555EA2116EDC2D3EFA1347406EBA1D182`（Release GUI 子系统，无黑框；包含在线引擎状态汇总与启动探测修复）。
- 默认启动脚本：[启动 冬冬音乐.bat](../启动%20冬冬音乐.bat)；停止脚本：[停止 冬冬音乐.bat](../停止%20冬冬音乐.bat)。桌面快捷方式已由 [tools/make_shortcut.ps1](../tools/make_shortcut.ps1) 重定向到 Rust 可执行文件。
- 源码构建脚本：[rust-backend/build.ps1](build.ps1)；锁定依赖见 [Cargo.lock](Cargo.lock)。
- 隔离验收：[tools/test_rust_backend.py](../tools/test_rust_backend.py)；基准：[tools/bench_rust_backend.py](../tools/bench_rust_backend.py)。
- 原始实测数据：[build/rust-backend-bench.json](../build/rust-backend-bench.json)；窗口改造前真实 Edge 运行截图：[build/rust-backend-live.png](../build/rust-backend-live.png)。

所有自动测试和基准都在 `%TEMP%` 的副本目录运行；真实切换只启动新主程序并以正常退出接口停掉旧进程。切回不存在：旧 Python 启动器、PyInstaller 打包/发布/回滚副本、CLI/自检/首次安装批处理、Tk 备用界面均已删除。仓库不跟踪 `build/` 下的可执行文件，克隆后按下方说明构建；运行所需的 Python 依赖、官方 go-music-dl v1.1.11 组件和 Chromium 内核浏览器请按根目录 README 准备。

## 怎么运行

### 1. 默认混合模式：保留原来的全部能力

双击桌面 `冬冬音乐` 或根目录 `启动 冬冬音乐.bat`。无需守着一个控制台、也无需手开网址：Release 是无黑框 GUI 程序，自动在后台启动兼容工作进程，约 2 秒打开 Chromium 内核（默认 Google Chrome）播放器窗口并挂上托盘。

- Rust 是唯一对外 HTTP 入口；默认公开端口 **8765**。`GET /api/health` 返回 `engine=rust`、`worker=ready`、`onlineEngine=go-music-lib`、`goVersion=v1.1.11`、13 个在线源；需要显式回滚时显示 `onlineEngine=musicdl-legacy` 和 `musicdl=2.14.2`。
- Rust 自动用当前 Python 启动 `app.py --port=<内部空闲端口> --ui-port=<公开端口>`；默认尝试 `18765`，被占用向后找空闲端口，只绑定 `127.0.0.1`。桌面模式下工作进程不传 `--no-window --no-tray`，而是把托盘、原生关窗隐藏守卫和 Chromium 窗口指向 Rust 公开端口，所以原有关窗续播、歌词、托盘功能继续可用。
- 兼容工作进程只承接未迁移的接口，Rust 正向转发并流式返回响应，不把音频/大响应读进内存。浏览器、API 客户端和桌面歌词都连接公开的 Rust 端口。
- 再次启动会先探测本机已有 Rust 实例（`engine=rust`），只通过本地 `/api/tray/action` 唤回窗口后退出；不会拉起第二套进程。若已有实例的兼容进程尚在启动，新进程也直接退出而不再绑定第二个端口。
- 退出：托盘右键「退出冬冬音乐」、双击 `停止 冬冬音乐.bat`，或 `POST http://127.0.0.1:8765/api/shutdown`。Rust 等兼容进程执行关窗/收托盘后结束；若从托盘退出的是兼容宿主，Rust 监听自己 `Child` 的退出并随之关闭，不留下只监听的空壳。**退出语义（2026-12-25 修复）**：`/api/shutdown` 置主动关闭标志；Python 托盘/空闲路径直接 `os._exit(0)`，不经过该 API。监视器同时检查 `ExitStatus::success()`，退出码 0 按正常结束安静收尾并返回 0，只有非零/异常或启动失败才诊断；回归见 `tools/test_launcher_diagnostics.py` 的 clean-worker-exit 场景。
- Windows 上用 Job Object（`KILL_ON_JOB_CLOSE`）托管自己拉起的兼容进程：即使 Rust 被强制结束，系统也会在其句柄关闭时回收该工作进程及其子进程。
- 自动测试/基准须传 `--no-shell`，它才以 `--no-window --no-tray` 起内部进程，不弹窗、不挂托盘。Python 不在 PATH 时可设 `DD_PYTHON` 指向解释器，默认使用 `python -X utf8`。

**数据提醒：** 当前只有一个主服务写项目根下的 `config.json`、`runtime/playlists.json`。旧账号、歌单、外观继续沿用，不另建新数据目录；不要再手动启动旧 Python 宿主或把 `app.py` 当独立服务运行，以免两套进程争用端口和配置。需要试错时按下面测试方式用 `%TEMP%` 副本，不要对唯一真实数据另指一套不兼容的存储。

### 2. 纯 Rust 独立核心：证明可以脱离 Python 启动

```powershell
.\build\rust\dd-music-rs.exe --root="D:\吴智祺\软件\冬冬音乐" --port=8765 --no-worker
```

此模式毫秒级启动，但**只提供已迁移的本地能力**。没有在线音乐搜索、下载、平台账号、桌面歌词、托盘等；调用 `/api/search` 等未迁移路由会得到带说明的 `503`，不会伪造成成功。

### 3. 选项

| 参数 | 默认 | 说明 |
|---|---|---|
| `--root=DIR` | 从当前目录/可执行文件祖先找同时有 `web/app.js`、`app.py` 的根 | 项目根，配置/运行时/前端均相对它 |
| `--port=N` | `8765` | Rust 公开端口；占用则顺延最多 20 个；只监听 `127.0.0.1` |
| `--worker-port=N` | 公开端口 +10000 | Python 兼容进程内部回环端口 |
| `--no-worker` | 关 | 不启动 Python，进入独立核心模式 |
| `--no-shell` | 关 | 不打开播放器窗口、不挂托盘、不唤回已有实例；供自动验收/基准使用 |
| `--we-root=DIR` | 自动发现 | 额外允许的 Wallpaper Engine 资源根目录，可重复；测试用 |
| `--help` | | 参数速览 |

## Rust 到底接管了什么

| 能力 | 当前实现 | 说明 |
|---|---|---|
| `/`、`/index.html`、`/favicon.ico`、`/web/*` | **Rust 原生** | `tokio::fs` 打开后分块流式发送，规范化路径并检查仍在 web 根内；MIME 按扩展设置 |
| `/api/ping`、`/api/health`、`/api/about`、`/api/changelog`、`/api/assetver` | **Rust 原生** | `/api/ping` 只用于启动器识别已有 Rust 实例，纯内存应答、不碰 Python；health/about 明示 `engine: rust`，以有界等待读取兼容进程真实 health，汇总 `onlineEngine`、go 版本、在线源数、许可证与回滚状态；不冒充纯 Rust，也不把新引擎标成旧 musicdl |
| `GET/POST /api/config` | **Rust 原生** | 兼容 UTF-8 BOM 读取；白名单字段更新；appearance 浅合并；保存到临时文件再替换；混合模式将更新同步给兼容进程 |
| `/api/pl`、`/api/pl/songs`、`/api/pl/export` | **Rust 原生** | 喜欢/自建歌单读取、去重键、封面/时长展示、JSON/M3U8 导出 |
| `/api/pl/new`、`rename`、`delete`、`like`、`add`、`remove`、`reorder`、`import` | **Rust 原生** | 自建上限、喜欢顶置/取消、批量加入移除、排序、本程序 JSON / M3U 导入；写临时文件、保留 `.bak` 后替换 |
| `/api/media` | **Rust 原生** | 只允许原版图片/视频扩展名；完整文件、`bytes=start-end`、`bytes=start-`、`bytes=-suffix`、HEAD；206 + Content-Range，打开文件 seek 后仅流式读取请求范围 |
| `/weweb/{token}/{*rel}` | **Rust 原生** | 网页壁纸 iframe 同源资源；解码目录必须在允许的 WE 根内，canonicalize 防 `..`/编码穿越，资源扩展名白名单，目录默认 `index.html` |
| `/api/sources`、`/api/playback-sources`、`/api/wallpaper` 扫描、搜索/解析/直链/下载/推荐、本地库扫描/标签/歌词、封面代理、缓存、账号登录、托盘/窗口/桌面歌词/文件对话框等 | **兼容工作进程代理** | 由 Python `app.py` 处理；v1.4.2 的搜索/解析/取流/歌词默认再交给独立回环 go sidecar，下载任务、账号、本地库等仍由 Python 承载。Rust 只做本机 HTTP 转发，新引擎的真实可用性受 go-music-dl 与第三方平台限制 |

独立模式的 capabilities 可见 `/api/health`。截至 v1.4.2，**没有原生实现** go-music-lib 的 13 个在线源、签名/登录生态、受控解析、下载任务、本地音乐库与标签读取、音频代理、壁纸发现/解析或桌面歌词。托盘、窗口与桌面宿主由 Rust 入口协同调度，实际托盘/窗口守卫仍由内部兼容进程执行。v1.4.2 改的是 Python 侧在线引擎与调度，并没有把这些能力迁成 Rust 原生，因此不是“全后端纯 Rust”。混合模式的在线 API 仍依赖 Python 与 go sidecar。

## 实测性能（最终二进制，同机隔离对比）

环境：Windows 11，AMD Ryzen 9 9955HX（16 核 32 逻辑处理器），Python 3.15.2，aiohttp 3.14.5，同机回环 HTTP/1.1 持久连接。数据为最终默认二进制重建后的 `build/rust-backend-bench.json`；不同机器/后台负载会变。自动基准的混合模式传 `--no-shell`，不弹 Edge/托盘；默认桌面启动还包含开窗、托盘挂接，不把下表冷启动当作桌面窗口就绪时间。

- **冷启动**：从创建进程到端口接受连接；Python 还等 `/api/health` 成功，混合还等兼容进程 `worker=ready`。Rust 原生跑 5 次取中位，其余 3 次。Python 数值已包含导入原后端和 musicdl 的时间。
- **小请求串行**：单 aiohttp 客户端、并发 1、预热后测 1.5 秒。
- **并发吞吐**：4 个独立客户端进程 × 每进程 8 个异步任务，总计提供 32 并发，预热后测 2 秒；四进程是为了不把单个 Python 测试客户端事件循环当服务器上限。没有请求错误或长度断言失败。
- **流式文件**：`app.js` 实测 368,010 字节；Range 是 `bytes=0-1048575`，脚本校验 HTTP `206` 且每次实际收到 1,048,576 字节，不是拿整文件下载冒充。吞吐为客户端端到端接收速率，受同机客户端 CPU/内存带宽共同影响。

| 场景 | Python 原后端 | Rust 原生核心 | 原版 / 原生 | Rust + Python 兼容进程 |
|---|---:|---:|---:|---:|
| 冷启动中位数 | 1633.1 ms | **44.5 ms** | **36.70× 更快** | 2046.4 ms（多拉起一层，本轮慢约 25.3%） |
| `GET /api/health`，并发 1 | 3,951.4 req/s，p50 0.19 ms | **6,673.2 req/s，p50 0.11 ms** | 1.69× | 5,712.7 req/s，p50 0.14 ms |
| `GET /api/health`，并发 32 | 8,330.9 req/s，p95 7.27 ms | **42,510.9 req/s，p95 0.92 ms** | **5.10×** | 43,972.4 req/s，p95 0.89 ms |
| `GET /api/pl` 歌单概览，并发 32 | 5,179.8 req/s，p95 9.65 ms | **43,008.3 req/s，p95 0.93 ms** | **8.30×** | 43,579.6 req/s，p95 0.90 ms |
| `GET /web/app.js`，并发 32 | 771.1 req/s / 270.6 MiB/s，p95 290.07 ms | **5,101.7 req/s / 1,790.5 MiB/s，p95 7.23 ms** | **6.62× 吞吐** | 5,060.2 req/s / 1,775.9 MiB/s，p95 7.29 ms |
| `GET /api/media` Range 1 MiB，并发 32 | 337.6 req/s / 337.6 MiB/s，p95 391.50 ms | **2,368.1 req/s / 2,368.1 MiB/s，p95 16.01 ms** | **7.01× 吞吐** | 2,342.3 req/s / 2,342.3 MiB/s，p95 16.18 ms |

解读：

1. **收益主要来自 Rust 原生托管的本地路径**：冷启动约 37 倍、较高并发的小 JSON 约 5 倍、歌单概览约 8 倍、连续文件传输约 6.6–7 倍。单个小请求串行约 1.69 倍，因为延迟只有零点几毫秒、还含客户端开销，不能拿满载倍率宣传串行延迟。本表是切换后二进制重跑的完整一轮；绝对吞吐受同机后台负载影响会波动，和此前各轮数字不能混用。
2. **混合模式不用为原生路由再经过 Python**：表中 health、歌单、静态、Range 都是 Rust 直接处理，混合模式数字接近原生核心。但混合启动还须拉起 Python，本轮冷启动约 2.05 秒、比 1.63 秒的 Python 基准慢约 25%（前两轮约 1.59 秒，本轮较慢，存在明显波动）；不能拿纯 Rust 的 44.5 ms 宣传默认启动，也不能承诺后续启动一定更快。
3. **没有测也不敢声称**：在线音乐搜索、下载、账号、在线解析等仍由原 Python 执行且依赖第三方网络，未纳入吞吐对比，不会因这次改动自动变快。没有测长时间运行内存/CPU 曲线、断网/账号失效或 Windows 长期稳定性。
4. 调优记录：初版 `ReaderStream` 默认 4 KiB 分块在高并发文件传输时吞吐明显偏低；改为 64 KiB 有界缓冲后，得到上表约 2.3 GiB/s 的端到端接收吞吐，仍是边读边发，没有把大文件整体缓存。不要只看第一个原型数字。

## 验收与复现

```powershell
# 构建（需要安装 Rust GNU 工具链；本机在 %USERPROFILE%\.cargo\bin）
powershell -NoProfile -ExecutionPolicy Bypass -File .\rust-backend\build.ps1

# 隔离功能验收（纯 Rust 核心 → 重启持久化 → Python 读同一份数据并改名 → Rust 读回 → 混合模式 + 真实 Edge）
python -X utf8 .\tools\test_rust_backend.py

# 重建基准 JSON（不访问真实配置/歌单，不调用在线音乐源）
python -X utf8 .\tools\bench_rust_backend.py
```

`test_rust_backend.py` 实际通过项：

- 复制的 `web`、`vendor`、`app.py` 等与临时配置；Rust `--no-worker` 独立启动。
- 前端 HTML/JS/CSS/图标字节比对；`..`、URL 编码斜杠、反斜杠穿越尝试不泄露 `app.py`。
- 配置读取、白名单更新、appearance 合并、落盘，以及重启保留。
- 喜欢/去重、建单/改名、批量加/移除、排序、单曲分页、JSON 与 M3U8 导出、M3U8/JSON 导入、删单。
- 16 MiB 媒体完整读取逐字节一致、字节区间、后缀区间、HEAD、扩展名拒绝。
- 模拟 Wallpaper Engine 文件夹：允许根内 HTML/JS/CSS 返回；目录外 token、`..` 穿越、不允许的 `.exe` 拒绝。
- 独立模式未迁移 API 返回 503。
- Rust 停掉后用**原 Python 后端**读取同一临时数据：列表 id/名称/歌曲数/喜欢键完全一致，Python 改名后 Rust 重启读到 Python 的结果；证明不是另造一套不兼容数据格式。
- 混合模式：Rust 进程拉起自己的 Python 工作进程，代理 `/api/sources` 实际返回 57 个源；原生写配置后读取内部工作进程配置确认已同步。
- **在线播放路径回归**：兼容工作进程 `/api/about` 的 `runtime.app_dir` 必须是普通盘符路径而非 `\\?\D:\...`。曾因把 canonicalize 的扩展前缀原样传给 Python，musicdl 初始化把缓存路径截成 `\\?\D:/`，所有在线解析都报 WinError 2；Rust 交给 Python 的参数/工作目录和 Python 的 `APP_DIR` 现都做了归一化，并有断言防回归。
- **真实播放复验（最终切换版二进制，实际默认入口）**：桌面启动后的 Rust 实例在 `127.0.0.1:8765` 返回 `engine=rust / worker=ready / sources=57`；经公开入口 `/api/playback-source` 解析 QQ 音乐《晴天》成功（本轮返回 FLAC，186,980,254 字节，约 24.3 秒，文件格式/清晰度和耗时取决于第三方）；再经公开 `/api/stream?sid=p1` 请求前 64 KiB，实测 `206`、`Content-Range: bytes 0-65535/186980254`、`audio/flac`、恰好 65,536 字节且以 `fLaC` 魔数开头。另一次修复后单独探针返回的是 MP3/`audio/mpeg`/ID3，因此并非写死格式。该在线检查需要第三方可用，不放进每次自动测试。
- 真实 Edge 用临时独立 profile 打开 Rust 端口：标题冬冬音乐、18 个主题卡、31 档玻璃、CSS-only 实时模糊生效、无 liquidGL 残留画布、选中的真实 Wallpaper Engine 网页壁纸经 Rust `/weweb/` 加载且 iframe 文档 complete。截图见 `build/rust-backend-live.png`。
- 自动验收的关闭 Rust 后其内部 Python 回环端口已关闭；另启动一个混合实例后直接 `TerminateProcess` 强杀 Rust（不走正常清理），兼容工作进程被 Job 回收、端口关闭。测试脚本退出清理临时目录，不触碰真实 8765。
- **桌面生命周期在首次正式切换时实测**：通过新启动脚本启动后，Rust PID 为唯一 `dd-music-rs.exe`，其下只有自己拉起的内部 Python 和 `--app=http://127.0.0.1:8765/` Edge；`/api/tray` 返回 `available=true, windowOpen=true, resident=true, port=8765`、原生守卫 hooks=2。再次启动只唤回已有实例（约 70ms 退出，Rust/worker 仍各 1 个）。托盘隐藏后 `windowHidden=true/windowOpen=false`，叫回后恢复 `windowOpen=true`。新 `停止` 脚本退出 Rust、worker、Edge app 和 8765 监听；托盘 quit 也由 Rust 监听到自己的 worker 退出，Rust/worker/Edge/端口全部归零。重启官方启动脚本后再次健康、托盘和窗口就绪。

已知边界与未覆盖：

- 当前是默认运行版，但不是全后端纯 Rust 的生产级替代；歌单导入只声称覆盖本程序导出格式的常见 JSON、`songs/liked/lists[0].songs` 与 M3U8 EXTINF 子集，不保证任意第三方歌单格式。歌单 RPC 的边角响应形状也未逐字段断言与 Python 完全相同（核心 CRUD、导出数据、Python 双向读取已验证）。
- `/api/changelog` 是原生 Markdown 简易解析；`/api/about` 的许可证/运行时是面向运行版的整理，不逐字复制原 Python 数组。前端真实加载通过。
- 混合模式不会热重启兼容工作进程；其就绪前旧 API 可能返回代理 502/暂时失败，health 的 `worker` 会从 starting 到 ready/unavailable。只有已在 Rust 内存/落盘的数据由 Rust 保证；旧能力仍用 Python 自己的存储。
- 已完成本机默认切换：桌面快捷方式与启动/停止入口改为 Rust，旧 Python 可执行版、发布/回滚副本、备用界面和旧批处理已删除。v1.4.2 源码与说明随版本标签发布，不附旧式单文件 EXE 包；历史上 `.git` 的已提交记录没有被重写，本机工作目录没有保留可直接启动的旧 Python 运行副本。`tools/make_exe.py` 等旧打包脚本不是现行入口，推荐只用 Rust 构建脚本。

## 从源码构建

本机原先无 Rust；本轮用官方 rustup 安装到用户目录，工具链 `stable-x86_64-pc-windows-gnu`，本次编译使用 rustc/cargo 1.100.1。未改系统 PATH。`rust-backend/.cargo/config.toml` 使用 rustup 自带 `rust-lld`，因为项目路径含中文时外部 mingw ld 会丢 Unicode 响应文件路径；`cargo build --release --locked` 已通过。

```powershell
$env:Path="$env:USERPROFILE\.cargo\bin;$env:Path"
Set-Location .\rust-backend
cargo fmt --check
cargo check
cargo build --release --locked
# build.ps1 会把 target\release\dd-music-rs.exe 复制到 ..\build\rust\dd-music-rs.exe
```

profile：release、opt-level 3、LTO thin、codegen-units 1、strip、panic=abort、Windows GUI 子系统。交付二进制约 1.64 MB；它仍需系统 Python 和已装依赖作为内部兼容工作进程，不是独立绿色单文件。保留 `app.py` 与环境是为了当前在线功能和桌面宿主，不是保留可回退的旧运行版。
