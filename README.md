# Photo Retouch Engine（AI 人像调色修图引擎）

> **仓库：`photo-retouch-engine`**（克隆到你本机的目录即为仓库根，示例用 `C:\dev\photo-retouch-engine`；MIT License，Python ≥3.12，`engine_version = 0.1.0`）（独立 Git 仓库，MIT License，Python ≥3.12，`engine_version = 0.1.0`）

面向外部 AI Agent 的**无头**人像调色 / 修图引擎。外部 AI 是大脑与眼睛（看图、与用户沟通、审美取舍），
引擎负责确定性像素管线、非破坏 EditStack、客观指标、质量门与严格审批门禁。
**引擎内不接任何云端 LLM/VLM API，核心管线严格无头（`src/`、`scripts/`、`skills/`、`tests/` 不含任何 GUI import）；仓库顶层另附可选、独立的 PySide6 只读监工窗口 `supervisor_gui/`。**

**2026-12-28 核心定位收口**：本引擎是给 Agent 用的「**调色 + 修容**」专用工具，核心为 `portrait.retouch`
（原生 P6S：`skin → contour → body_contour`）→ `color.grade` / `color.apply` → `export.image`。**落雪合成与自动去路人
不在核心**：需要时由 Agent 用外部专用工具完成（去路人在进入本引擎之前，加雪等合成在引擎导出之后）。旧的
`cleanup`/`snow` 命令只向后兼容历史项目，核心启动不再依赖 LaMa / snow / 外部 P5 轮廓驱动。

## 四条架构原则（用户拍板，不许偏离）

1. 核心四件套为 **Engine Daemon + 瘦 CLI + MCP stdio Server + 瘦 Skill**，全部无头运行、外部 AI 当大脑；另提供可选的只读 PySide6 监工窗口 `supervisor_gui/`（顶层独立包，仅供人工观察，不参与决策、不写状态）。
2. 外部 AI 看图决策，引擎只做执行、指标、门禁，**不替用户选审美方案**。
3. 另起独立仓库（本仓库），独立 `git init`，MIT LICENSE。
4. **绝不触碰**配置保护名单中的正式照片目录与线上修图 job；开发测试只用
   `skimage.data.astronaut()` 与自造合成图。受保护目录在 `configs/default.yaml` 黑名单里，路径校验先于读盘。

## 架构图

```text
                           ┌────────────────────────────────────────────────────────────┐
 外部 AI（豆包工作 / DSH …）│  大脑 + 眼睛：看图、与用户对话、审美取舍、真实发图与等回复     │
                           └───────────────┬───────────────────────┬────────────────────┘
                                           │ MCP stdio (NDJSON)    │ 瘦 CLI (stdout=1 JSON 信封)
                       ┌───────────────────▼───────────────┐  ┌───▼──────────────────────────┐
                       │ mcp_stdio.py （18 工具, 零依赖）  │  │ cli.py / client.py           │
                       │ --mode local 进程内 dispatch       │  │ --local 或 HTTP → daemon     │
                       │ --mode http 经 client.call          │  └───┬──────────────────────────┘
                       └───────────────────┬───────────────┘      │
                                           └──────────┬─────────────┘
                                                      ▼
                                    ┌────────────────────────────────────┐
                                    │ bus.dispatch(command, params, ctx) │  31 个命令 + 严格 Pydantic Schema
                                    │ 统一信封 / 错误码 / clamped         │
                                    └───────┬────────────────────┬───────┘
                                            ▼                    ▼
                          ┌────────────────────────┐   ┌───────────────────────────────┐
                          │ project.py 非破坏项目   │   │ batch/: propose → deliver →   │
                          │ state.json + BUSY.lock │   │ approve → finalize 审批状态机   │
                          │ EditStack 分支/cursor   │   │ staging + 哈希绑定 + resume    │
                          └───────────┬────────────┘   └──────────────┬────────────────┘
                                      ▼                               ▼
                    ┌────────────────────────────────────────────────────────────────┐
                     │ pipeline/render.py：retouch(skin→contour→body_contour) →       │
                     │ resize → color(region_color_engine 保护罩) → [旧 snow 兼容]     │
                     │ cache(StageCache) · P6S 几何/纹理门 · preview/comparison/detail  │
                    └──────────────────────────────┬──────────────────────────────────┘
                                                   ▼
                    ┌────────────────────────────────────────────────────────────────┐
                    │ export/: preserve_metadata + 独立 read_metadata 复核 → 成片     │
                    │ (JPG q95 / TIFF) + exif_report + 原图 sha 未变                  │
                    └────────────────────────────────────────────────────────────────┘

 核心只读来源（绝不写）：共享 venv 的 photo-grade-retouch 脚本（color/retouch/metadata/io）。
 旧 cleanup/snow 与 P5 wrapper 为按需懒加载（snow_engine / lama_engine / P5 顶层 .py 导入失败不影响核心 SOP）。
```

## 五个入口（同一个总线，行为一致）

| 入口 | 用法 |
| --- | --- |
| MCP stdio | 18 个工具，`--mode local`（推荐）或 `--mode http`（连 daemon），见下文配置 |
| 瘦 CLI | `python -m photo_engine.cli call <command> --params-file f.json [--local] [--expected-state-token t]` |
| HTTP Daemon | `POST http://127.0.0.1:8765/v1/call`，请求头 `X-Photo-Engine-Token`（`GET /health` 免鉴权） |
| Python | `from photo_engine.bus import dispatch; dispatch("schema.get", {})` |
| 瘦 Skill | `skills\photo-engine\SKILL.md`（外部 AI 的 SOP；不自动安装） |

协议细节（统一信封字段、17 个错误码的 HTTP/CLI 映射、EditStack 槽位与锁语义、18 工具表、审批状态机）见
**[docs/PROTOCOL.md](docs/PROTOCOL.md)**；设计取舍与实测数字见 [docs/DECISIONS.md](docs/DECISIONS.md)；


> **导出分辨率（2026-12-27 修订）**：`export.image` / `batch.finalize` 默认成片 = EXIF-upright **原图像素**（不是
> `max_working_side` 的预览工作缓存）；可选 `export_max_side`（64–30000，只缩不放）。`max_working_side` 只影响交互
> 预览与工作缓存。清理蒙版默认 `expand_ratio=0.08`（多边形 / `mask_path` 自动 `dilate_px`），
> `cleanup_report.boundary_residue` 给出红边残留客观指标。详见 `docs/PROTOCOL.md` §5、§8 与 `docs/DECISIONS.md` D-020。

> **2026-12-28 原生 P6S 与 RAW 全尺寸修订**：`upright_dimensions()` 对 RAW 返回 None（不再把 NEF 的 160×120
> IFD0 缩略图当原图）；RAW 通过本仓库 `pipeline/raw_decode.py` 直接调用配置指定的 darktable-cli（5.8 的 `--width/--height`
> 必须在 `--core` 前），全尺寸原生解码（Nikon 5600×3728/3728×5600；Canon R7 原生解码阵列 6984×4660/4660×6984，
> 不截到 6000）。`decode_to_working_png(raw, ..., None)` 与 `export.image` 默认都是原生全尺寸。P6S 原生轮廓/形体
> 已在 `src/photo_engine/retouch/`；`vital_cream_rosy` 已校正为净白透粉（da +0.5~+1.8 / db ≤ +1.0，skin_protection
> 保持 0.72）。`metadata_source_path` 支持外部清理位图从原 RAW 继承 EXIF/ICC/GPS 而不放大像素。详见 `docs/DECISIONS.md` D-024。

## 目录结构（顶层）

```text
src/photo_engine/      bus.py handlers.py schemas.py editstack.py tokens.py project.py …
                      retouch/ (contour_beauty.py, registry.py — 原生 P6S 轮廓/形体与注册表)
                      pipeline/ (decode, raw_decode, masks, cleanup, retouch, grade, snow, render, analyze, cache)
                      batch/ (proposals, approvals, panels, guard) · daemon/ (server, main) · export/
                      mcp_stdio.py · cli.py · client.py · stdout_isolation.py · bootstrap.py · ranges.py
configs/default.yaml   受保护目录黑名单、端口、P6S 轮廓注册扩展、旧雪默认、阈值
schemas/commands.schema.json   运行期 Schema 快照（测试断言逐字节一致）
skills/photo-engine/SKILL.md   瘦 Skill（180–320 行）
scripts/verify/run_full_pytest.py 与 phase6_check.py；scripts/start_daemon.ps1 / stop_daemon.ps1
supervisor_gui/         可选的独立 PySide6 只读监工窗口（顶层独立包，不进入 src/ 无头核心）
tests/                  211 个 pytest（真实像素、真实 HTTP daemon 子进程、真实 MCP stdio 子进程、监工自检）
docs/                   PROTOCOL.md · DECISIONS.md
e2e_outputs/            端到端冒烟产物（已 gitignore，不入库）
```

## 环境：独立 `.venv` + 只读 `.pth` 挂载（不要 `pip install -e .`）

本仓库 `.venv` 由系统 Python 3.12 创建，只装轻量测试依赖（`pytest>=8,<9`、`jsonschema>=4.21,<5`、**`httpx==0.27.2`**）。
CUDA torch / mediapipe / opencv / fastapi / starlette 等重依赖通过 `.pth` **只读挂载**现有共享 venv：

```text
C:\pydeps\retouch-runtime\.venv\Lib\site-packages
```

- **绝不**在共享 venv 里 `pip install`；**绝不**在本仓库 `.venv` 里 `pip install -e .`（会触发 torch/mediapipe 重装）。
- 为什么 pin `httpx==0.27.2`：外部 `starlette==0.32.0.post1` 的 `TestClient` 需要旧的 `httpx.Client(app=...)`；0.28+ 会 TypeError。
- 为什么用 `.pth`：不复制 10GB 级依赖、不污染共享环境，又让本仓库 `.venv` 可独立导入。详见 `docs/DECISIONS.md` D-001。

环境复现（PowerShell）：

```powershell
$Repo = 'C:\dev\photo-retouch-engine'
$BasePy = 'C:\Python312\python.exe'
& $BasePy -m venv "$Repo\.venv"
[System.IO.File]::WriteAllText("$Repo\.venv\Lib\site-packages\zz_pgr_readonly_runtime.pth",
    "C:\pydeps\retouch-runtime\.venv\Lib\site-packages`r`n", [System.Text.Encoding]::ASCII)
& "$Repo\.venv\Scripts\python.exe" -m pip install --disable-pip-version-check --no-cache-dir "pytest>=8.0,<9" "jsonschema>=4.21,<5" "httpx==0.27.2"
```

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PYTHONPATH` | — | `<REPO>\src`（MCP 配置、CLI、pytest 都需要；pytest.ini 也写了 `pythonpath=src`） |
| `PYTHONUTF8` / `PYTHONIOENCODING` | — | `1` / `utf-8`（中文参数、中文产物名必须） |
| `PYTHONDONTWRITEBYTECODE` | — | `1`：**绝不**在只读外部源码目录生成 `__pycache__` |
| `PHOTO_CPU` | — | 测试固定 `1`（CPU 推理） |
| `PHOTO_ENGINE_RUNTIME_DIR` | `<REPO>\runtime` | daemon 的 `daemon.json / daemon.token / daemon.lock / daemon.log` 所在目录；`client.py`、`cli.py`、`daemon/main.py` 一致遵守（测试用 `tmp_path`，不碰生产 `runtime/`） |
| `PHOTO_ENGINE_PORT` | `8765` | daemon 端口（HTTP 仅监听 `127.0.0.1`；`--port` 优先）；测试用动态空闲端口 |
| `PHOTO_ENGINE_PROJECTS_DIR` | `<REPO>\projects` | 非破坏项目落盘目录（state.json / 预览 / cache / masks） |
| `PGR_SCRIPTS_DIR` | 外部技能 scripts 目录 | 只读覆盖 `photo-grade-retouch` 脚本来源 |
| `P5_SOURCES_DIR` | 外部修图任务目录 | 仅旧 P5 wrapper 兼容路径使用；**原生 P6S 核心不需要它**（核心不再向 sys.path 注入 P5 目录、不导入 V5/V6） |
| `PHOTO_ENGINE_LOCAL_CONFIG` | `<REPO>\configs\local.yaml` | 可指向任意未跟踪的 YAML 覆盖文件；深度合并到 `configs/default.yaml` 之上，可在 `engine.contour.profiles` 追加原生轮廓方案。**`protected_directories` 是硬底线并集，只增不减**。示例见 `configs/local.example.yaml` |
| `PHOTO_ENGINE_PROTECTED_DIRECTORIES` | 取自配置 | JSON 字符串数组，**追加**保护目录；不能删除/覆盖 `default.yaml` 的默认项（`[]`、假目录列表或非法 JSON 都保留默认项；非法类型项忽略） |
| `PHOTO_DARKTABLE`（可选） | 工具配置的 `darktable_cli` | 可显式覆盖 darktable-cli 可执行文件路径；不设时走 `read_skill_tool_config()` 的配置路径（本机默认 `D:\tools\darktable\bin\darktable-cli.exe`，darktable 5.8） |

**保护目录是硬底线（fail-closed）**：`configs/default.yaml` 的 `protected_directories` 永远是底；
`configs/local.yaml`（或 `PHOTO_ENGINE_LOCAL_CONFIG`）与 `PHOTO_ENGINE_PROTECTED_DIRECTORIES` 只能追加以外的目录，
合并结果 = 去重保序（默认名单 + local 追加 + env 追加 + `extra_protected_directories`）。
`paths.get_protected_directories(cfg)` 自身还会直读 `default.yaml` 取并集，并把当前生效的 `pgr_scripts_dir` 纳入保护；
任何配置写法（包括直接传 dict）都无法清空默认保护。路径规范化失败时回退纯字符串比较而不是跳过检查。

统一引导头：

```powershell
$env:PYTHONUTF8 = '1'; $env:PYTHONIOENCODING = 'utf-8'; $env:PYTHONDONTWRITEBYTECODE = '1'; $env:PHOTO_CPU = '1'
$Repo = 'C:\dev\photo-retouch-engine'; $Py = Join-Path $Repo '.venv\Scripts\python.exe'; $env:PYTHONPATH = Join-Path $Repo 'src'
Set-Location -LiteralPath $Repo
```

## Daemon 启停（只监听 127.0.0.1）

```powershell
& $Py -X utf8 -m photo_engine.cli daemon start            # 默认后台；自动写 daemon.json（pid/port/token_file/repo_root/started_at）
& $Py -X utf8 -m photo_engine.cli daemon status           # 健康 → 退出码 0；未运行 → 6 + daemon_not_running
& $Py -X utf8 -m photo_engine.cli daemon health           # GET /health（免鉴权）
& $Py -X utf8 -m photo_engine.cli daemon stop             # POST /v1/admin/shutdown → 等退出 → 校验 cmdline 后才可能 terminate
& $Py -X utf8 -m photo_engine.cli daemon start --foreground   # 调试：前台阻塞跑 uvicorn
# 薄封装脚本（同样遵守 PHOTO_ENGINE_RUNTIME_DIR / PHOTO_ENGINE_PORT）：
& 'C:\dev\photo-retouch-engine\scripts\start_daemon.ps1'
& 'C:\dev\photo-retouch-engine\scripts\stop_daemon.ps1'
```

- 单实例：`runtime\daemon.lock` 用 `msvcrt.locking(..., LK_NBLCK, 1)` 持锁整个进程生命周期；第二个 daemon
  立即 stderr 报错并 **exit 3**，绝不抢端口。`--host` 非 `127.0.0.1` → exit 2。
- Token：`runtime\daemon.token`（首次启动 `secrets.token_hex(32)` 生成）。除 `GET /health` 外**所有** HTTP 请求必须带
  `X-Photo-Engine-Token`，否则 401 `unauthorized`（常量时间比较）。**token 不写日志、不进信封**。
- 正常退出（SIGINT/SIGTERM 或 `/v1/admin/shutdown`）删除 `daemon.json`（只删 pid 匹配者）并释放锁。
- 绝不用 `taskkill /IM` 或按进程名杀进程；stop 只操作 `daemon.json` 记录的 PID，并在强杀前核验 cmdline/name。
- 客户端统一 `httpx.Client(trust_env=False)`（防本机代理劫持 127.0.0.1）与 `timeout=3600`。

## 瘦 CLI 调用示例（含中文 `--params-file`）

```powershell
# 1) 查 Schema（本地，不需要 daemon）
& $Py -X utf8 -m photo_engine.cli schema --command color.apply

# 2) 核心 P6S 修容（先 project.open，再用上一步 state.state_token）
$p = Join-Path $env:TEMP 'pe_retouch.json'
@{
  project_id = 'p_demo'; contour_preset = 'P6S_正脸柔塑B'
  params = @{ blemish = 0.44; smoothing = 0.50; even_tone = 0.60; texture = 1.0 }
  expected_state_token = '<上一步返回的 state.state_token>'
} | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $p -Encoding UTF8
& $Py -X utf8 -m photo_engine.cli call portrait.retouch --params-file $p --local

# 3) 调色试算：总线命令是 color.grade（MCP 的 color_apply trial:true 会映射它），不改栈
$p2 = Join-Path $env:TEMP 'pe_color_grade.json'
@{
  project_id = 'p_demo'; preset_id = 'porcelain_rosy'
  grade_delta = @{ exposure = 0.06; shadows = 10.0; temperature = -1.0 }
  max_side = 800
} | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $p2 -Encoding UTF8
& $Py -X utf8 -m photo_engine.cli call color.grade --params-file $p2 --local
# 看返回 artifacts.preview/comparison/detail，再用同参数 color.apply 入栈

# 4) 不起 daemon，进程内直接跑；其它读命令见 schema
& $Py -X utf8 -m photo_engine.cli call presets.list --local
# 5) 走 HTTP（没起 daemon 会自动拉起；--no-auto-start 禁用自动启动）
& $Py -X utf8 -m photo_engine.cli call project.get --params '{"project_id":"p_demo"}'
```

- `--params` / `--params-file` 必须是 JSON **对象**；`--params` 在文件 dict 上**顶层浅合并**（inline 覆盖）。
- stdout 纯净：结果是一个 `json.dumps(envelope, ensure_ascii=False, indent=2)`；日志 / MediaPipe C++ `INFO:` 全部改道 stderr。
- 退出码：`unknown_command/validation_error/unknown_param/protected_path`→2；`stale_state/busy/approval_state_invalid/manifest_mismatch/batch_cancelled`→3；
  `approval_required`→4；`quality_gate_failed/distinctness_failed`→5；`project_not_found/batch_not_found/daemon_not_running`→6；其他→1。

## MCP stdio 配置

通用三要素：`command`（可执行文件）+ `args`（启动参数）+ `env`（子进程环境，至少 `PYTHONPATH`）。

```json
{
  "mcpServers": {
    "photo-engine": {
      "type": "stdio",
      "command": "C:/dev/photo-retouch-engine/.venv/Scripts/python.exe",
      "args": ["-X", "utf8", "-m", "photo_engine.mcp_stdio", "--mode", "local"],
      "env": {
        "PYTHONPATH": "C:/dev/photo-retouch-engine/src",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1"
      }
    }
  }
}
```

- **通用 MCP 客户端**：把这段 JSON 放进其 MCP server 配置（直接粘贴 `mcpServers` 形式）；若界面是逐字段填写，
  就分别填 `command` / `args` / `env` 三要素；`type` 选 `stdio`。
- **豆包工作**：在 MCP 连接/工具配置里新增一个 stdio server，同样填这三要素（`command`、`args`、`env`）。
  配好后先给豆包发一张测试图 + “用 photo-engine 先 `schema_get`”，确认工具列表出现 18 个 photo-engine 工具。
- **DSH**：在 DSH 的 MCP 配置里新增 stdio server（若配置结构是 `mcpServers`，直接粘贴上面的 JSON；若是逐字段 UI，
  按三要素填）。DSH 的 MCP 配置字段名可能随版本变化，**以界面/文档实际字段为准**；`env.PYTHONPATH` 必须指向本仓库 `src`。
- **连运行中的 daemon**（多客户端共享缓存）：先 `cli daemon start`，把 `args` 改成
  `["-X", "utf8", "-m", "photo_engine.mcp_stdio", "--mode", "http"]`；其余不变（`PHOTO_ENGINE_PORT` 可覆盖端口）。
- 18 个工具：`engine_health, schema_get, project_open, project_get, project_set_scene, image_analyze, object_prepare_masks,
  object_apply_cleanup, portrait_retouch, color_apply, snow_apply, editstack_control, export_image, batch_propose,
  batch_deliver_previews, batch_approve, batch_finalize, batch_control`（映射表见 `docs/PROTOCOL.md` §6）。
- 协议：NDJSON 每行一个 JSON-RPC 2.0 对象（**不是 Content-Length**）；通知（无 id）永不回复；非法 JSON 行回 `-32700` 后继续；
  `stdin` EOF → 立即 exit 0。入口先装 **fd 级 stdout 隔离**（fd1 与 Win32 STD_OUTPUT_HANDLE 改指 stderr），C++ 日志不会污染协议。
- 运行中调试：`& $Py -X utf8 -m photo_engine.mcp_stdio --mode local` 可直接在终端逐行喂 JSON 看回复（协议流走原 stdout）。

## 瘦 Skill 与安装（**需用户确认，默认不执行**）

瘦 Skill 源文件：**`C:\dev\photo-retouch-engine\skills\photo-engine\SKILL.md`**（YAML frontmatter `name: photo-engine`，
正文 180–320 行：角色边界、三种接入、核心纪律、P6S 核心单张 SOP（`retouch → color`）、逐张定制调色要点、外部协作顺序、旧批量审批 SOP、交付核验、错误码速查、18 工具速查）。

**本仓库绝不自动写入任何客户端技能目录。** 只有用户明确说“安装”后，才运行下面的复制命令（复制整个目录）：

```powershell
# 1) 豆包工作用户技能目录（先确认目标目录已存在；不要覆盖现有 photo-grade-retouch）
$src = 'C:\dev\photo-retouch-engine\skills\photo-engine'
$dstDoubao = Join-Path $env:LOCALAPPDATA 'Doubao\User Data\Profile 7\.doubao\agent_mode\workspace\.user_skills\photo-engine'
if (Test-Path -LiteralPath $dstDoubao) { throw "目标已存在，请先与用户确认是否覆盖：$dstDoubao" }
Copy-Item -LiteralPath $src -Destination $dstDoubao -Recurse

# 2) DSH 用户技能目录
$dstDsh = Join-Path $env:USERPROFILE '.dsh\skills\photo-engine'
if (Test-Path -LiteralPath $dstDsh) { throw "目标已存在：$dstDsh" }
Copy-Item -LiteralPath $src -Destination $dstDsh -Recurse
```

> 未经授权，不得把 Skill 复制安装到任何现有客户端技能目录，也不得覆盖现有技能；这是红线。本仓库的测试和脚本都不会去写这些目录。
> 安装前确认 MCP 配置的 `command` 与 `env.PYTHONPATH` 指向本仓库真实路径。

### 外部 AI 发图方式（豆包工作 vs DSH）

- **豆包工作**：用 `<RichMediaCard>` 图片卡片把本地 `方案总览.jpg` 与面部对比图发给用户。
- **DSH**：用 Markdown 图片 `![方案总览](D:/正斜杠绝对路径.jpg)` 或 DSH 的 `present` 工具；**切勿在 DSH 输出 `<RichMediaCard>`**。
- **发图同一轮禁止 `batch_deliver_previews` / `batch_approve`**：必须结束本轮，等用户下一轮回复后再继续。
- 若当前模型没有视觉能力：如实说明“预览已生成，需你/视觉模型确认”，不得声称已看过预览图，更不得代选。

## PySide6 监工窗口（可选，只读）

定位：**供人（用户）实时看进度和预览的只读监工面板**，不替代外部 AI 大脑。选哪套调色、是否满意、批准哪个方案，
仍然必须在豆包工作 / DSH 对话里完成；监工窗口没有“自动选方案”“代为批准”“跳过 token 导出”按钮。

### 安装依赖（装在共享 `.venv` 之外）

仓库 `.venv` 是轻量共享测试环境（重依赖靠 `.pth` 挂载），**禁止往 `.venv` 里装 PySide6**。推荐装到仓库外独立目录：

```powershell
# 用仓库 .venv 的 pip 下载并解压到独立目标目录，不写 .venv/Lib/site-packages，也不写 .pyc
.\.venv\Scripts\python.exe -X utf8 -B -m pip install --no-compile --only-binary=:all: --target .pyside6_lib PySide6-Essentials
```

`supervisor_gui/_qt.py` 按以下顺序查找 PySide6：环境变量 `PHOTO_ENGINE_PYSIDE6_DIR` → 默认外部目录
`D:\pydeps\pyside6` → 仓库本地隔离目录 `.pyside6_lib`（已加入 `.gitignore`）。找不到时打印上述安装命令，
绝不自动联网安装。其它机器安装后设置 `PHOTO_ENGINE_PYSIDE6_DIR` 即可。

### 启动方式

```powershell
cd C:\dev\photo-retouch-engine

# 方式 1：双击或运行 bat（自动用仓库 .venv 的 python 并加 -B，不写 __pycache__）
.\supervisor_gui\launch_supervisor.bat

# 方式 2：指定额外监看的项目根目录 / 单个项目目录 / 批量目录（可重复多个）
.\supervisor_gui\launch_supervisor.bat --projects-path "C:\data\photo-projects" --batch-path "e2e_outputs\part_b\batch"

# 方式 3：命令行直接运行（等价）
.\.venv\Scripts\python.exe -X utf8 -B -m supervisor_gui
```

不传参数时默认读取 `PHOTO_ENGINE_PROJECTS_DIR`（或仓库 `projects/`）以及 `runtime/project_index.json` 里登记的所有项目
（跨目录项目自动找到）。界面左上角「添加监看目录…」可以随时添加其它项目根目录或批量目录；自定义监看路径仅在本次窗口会话有效。

### 能看到什么

- **项目详情**：源文件路径与尺寸（仅 stat 存在性检查，**从不读取 RAW 原片字节**）、当前分支与 revision、与引擎 `compute_state_token` 完全一致的 `state_token`（可一键复制）、`BUSY.lock` 与持有者 PID 存活状态（区分“运行占用中”和“残留锁”）。
- **修容质量门与 EditStack**：最新 `cache/retouch_*.json` 的 `quality_gate.pass`、子模块 `skin/contour/body_contour` 启用/应用状态、Jac 范围、五官核偏移、下巴偏移、皮肤纹理能量比，以及游标内操作栈与撤销重做尾计数。
- **已有预览图只读浏览**：自动列出 `previews/` 下的 `detail_*.jpg`、`compare_*.jpg`、`preview_*.jpg` 与工作底图，大图等比缩放预览（不重新跑模型渲染）。
- **批量审批状态机**：把 `job.json` 的 `status` / `approved` / `preview_delivery` 映射为 4 步进度（提案 → 交付待选 → 用户批准 → 全尺寸导出），展示 `proposals.json` 方案列表与 `final-report.json` 的原像素尺寸一致率、`metadata_ok` 计数和错误数，可直接看 `方案总览.jpg` 与面部统一细节对比图。
- **引擎进程与 daemon**：展示 `runtime/daemon.json` 对应进程状态，以及当前正在运行的 `photo_engine` CLI / MCP / daemon 进程（PID、角色、内存、时长）。

### 只读与性能硬约束

1. **零写入**：不打开项目 `state.json` 写入、不改变 `state_token`、不删 `BUSY.lock`、不调 `dispatch` 执行修图命令。测试断言读取前后 `state.json` 字节和 `mtime_ns` 完全不变。
2. **进程安全**：PID 存活检查只用 `psutil.pid_exists`（Windows 上绝不调用 `os.kill(pid, 0)`，因为 Windows 的 `os.kill` 对非 Ctrl 信号会真的 `TerminateProcess`）；绝不按进程名批量杀进程；自检用的临时探针子进程 stdio 全部指向 `DEVNULL`，结束时只对自己持有的 `Popen` 句柄终止。
3. **不拖慢界面**：数据读取在后台 daemon 线程执行，通过 Qt 信号回到主线程更新控件；图片按 `(路径, size, mtime_ns)` 签名缓存，只有变化才重新解码。`collect_engine_processes` 先只取 `(pid, name)` 筛出 `python*` 进程，再对候选查 `cmdline()`，且**只对匹配到 `photo_engine` 的进程**读 `memory_info()`（对全系统 500+ 进程读 `memory_info` 会触发休眠大内存进程换页停顿 5–7 秒）。
4. **无头核心隔离**：代码放在仓库顶层独立包 `supervisor_gui/`，不在 `src/`、`scripts/`、`skills/`、`tests/` 内，因此 `phase6_check.py` 的 `no_gui_imports` 硬门无需任何放宽即可 100% 通过。
5. **无重型推理**：界面进程只 import 轻量 `photo_engine.tokens` / `paths` / `store`（标准库 + yaml/psutil），自检断言 `numpy`、`cv2`、`mediapipe`、`torch`、`photo_engine.pipeline.render` 均未加载。

### 离屏自检（CI / 测试用）

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m supervisor_gui --self-test --screenshot-dir "$env:TEMP\supervisor_shots" --projects-path "<项目根目录>" --batch-path "<批量目录>"
```

`--self-test` 自动使用 `QT_QPA_PLATFORM=offscreen` 并设置 `QT_QPA_FONTDIR=C:\Windows\Fonts`（否则 FreeType 找不到系统字体导致中文全是方框），按 `QFontDatabase` 实际可用字体选 `Microsoft YaHei UI` → `Microsoft YaHei` → `Noto Sans SC` → `SimHei` 回退链，渲染三个页面截图并检查非空白、进程探针捕获、零重型模块加载后干净退出，输出 JSON 结果。

---

## 严格批量审批状态图（绝不可跳步、不可代用户批准）

```text
batch_propose
   ↓  status = awaiting_selection
   ├─(deliver_previews：真实发图后记录 confirmation + 哈希)──► awaiting_selection(has_delivery)
   │                                                                  │
   │                                                      (approve：用户真实选定 + user_confirmation)
   │                                                                  ▼
   │                                                              approved ──(approval_token / approval_record)
   │                                                                  │
   │                 finalize(only=[...] 或 out_dir≠"final") ──► approved (partial report: final-report-<slug>-partial.json)
   │                                                                  │
   │                 finalize(only=None, out_dir="final", resume=true) ▼
   │                                                            completed  ──► final-report.json
   │                                                            completed_with_errors
   └─(再 propose：清空 approval/交付凭证) ◄──────────────────────────┘
   运行中 batch_cancel / CANCEL.requested → batch_cancelled（安全边界停止；job 仍 approved，写 partial report）
```

- 每步哈希绑定：`manifest_sha256` / `proposals_sha256` / 各 `scheme_digest` / snow scheme digest / 代表图与总览 sha256 /
  source sha256；批准后改任何文件 → `manifest_mismatch`，必须重新 propose→deliver→approve。
- `batch_deliver_previews.confirmation` 必须如实描述真实发图（≥4 字，不含 `self-test`/`fixture`/`模拟`）；
  `batch_approve.user_confirmation` 填用户真实原话。**发图同一轮禁止 deliver/approve，必须等用户下一轮回复。**
- 旧批量兼容的雪门：`snow_summary.pass` 必须为 true——outdoor 全加雪，indoor/unknown 全跳过；有 mismatch 本次 finalize 记 error。新核心单张 SOP 不走 batch，也不调用 `set_scene` / `snow.apply`。
- 完整状态表与转移见 `docs/PROTOCOL.md` §7。

### 自动化验收脚本 ≠ 真实外部 AI（重要）

`scripts/verify/phase5_e2e.py` 的 Part B 是**无人值守的临时沙盒 E2E**：脚本把预览文件路径写进 `docs/E2E_REPORT.json`
并调用 `batch_deliver_previews` / `batch_approve`，确认文案如实写明“自动化 E2E 验收/沙盒状态机测试”。
它只验证状态机代码能跑通，**不是**在模拟或鼓励伪造用户确认。真实外部 AI 必须真的把预览发给用户并等用户下一轮回复，
绝不允许自己代替用户选择或填写 user_confirmation；Skill 与 README 都写明了这一区别。

## 测试运行方法

本仓库包含 **211 个 pytest**（真实像素、真实 HTTP daemon 子进程、真实 MCP stdio 子进程、监工窗口离屏自检等）。
跑测试前请确保 `pgr_scripts_dir`（`photo-grade-retouch` 的 `scripts` 目录）已配置好（见「环境」一节）。

```powershell
cd <REPO>
# 推荐：官方全量入口，自动写 scratch/pytest_junit.xml 与 HEAD 记录（不要用 pip install -e .）
& .\.venv\Scripts\python.exe -X utf8 -B scripts\verify\run_full_pytest.py

# 或直接 pytest
& .\.venv\Scripts\python.exe -X utf8 -B -m pytest -p no:cacheprovider tests -v
```

### 可选真实 RAW 解码测试（`.NEF` / `.CR3`）

有 3 个测试专门验证相机 RAW 原生尺寸解码与 EXIF 供体继承，需要真实的 `.NEF` 与 `.CR3` 样本文件（不入库）：

- `DSC_7745.NEF`（Nikon，验证 Orientation=6 原生像素尺寸 3728×5600）
- `IMG_7873.CR3`（Canon，验证 6984×4660 原生阵列不被 6000 截断）
- `DSC_7588.NEF`（Nikon，验证外部工具成片继承 RAW EXIF 而不放大像素）

把它们放进仓库根目录的 **`sample_raw/`**（已加入 `.gitignore`），或设置环境变量 `PHOTO_ENGINE_TEST_RAW_DIR` 指向样本所在目录即可运行；未提供样本时这 3 项会按预期 `skip`，其余 208 项照常全量运行。也可用 `PHOTO_ENGINE_TEST_PORTRAITS_DIR` 指定额外本地人像 PNG 目录追加调色契约检查。

---

## 隐私与安全设计说明

1. **不读/不写/不扫描** 配置 `protected_directories` 保护名单中的任何原片目录及其子目录；引擎对黑名单检查发生在任何列目录/读文件字节之前，并对 `Path.resolve()` 异常做 fail-closed 拒绝。
2. **保护名单只增不减**：`configs/default.yaml` 的 `protected_directories` 是默认底线，本仓库公开版预置 6 个通用占位路径；你自己的私人照片目录请写进 **gitignored 的 `configs/local.yaml`**（参考 `configs/local.example.yaml`）或环境变量 `PHOTO_ENGINE_PROTECTED_DIRECTORIES`（JSON 数组）追加保护。
3. **绝不覆盖原图**：导出路径经过严格校验，不能等于源文件或源文件所在目录；全尺寸导出核验原图像素尺寸、EXIF Orientation==1、GPS/ICC 保留和原片 sha256 未变。
4. **测试零隐私依赖**：公开版仓库不包含任何真人肖像测试文件或二进制 `.npz` 样本，测试肤色回归使用纯数学生成的非人脸肤色纹理（`tests/synthetic_skin.py`）与 `scikit-image` 离线自带的 NASA 公有领域人像（`skimage.data.astronaut()`）。
5. `configs/local.yaml`、`runtime/`、`projects/`、`scratch/`、`sample_raw/`、`e2e_outputs/` 均已 gitignore，严禁提交到远端。

---

## License

MIT（见 `LICENSE`）。


MIT（见 `LICENSE`，Copyright (c) 2026 PhotoEngine Builder）。
