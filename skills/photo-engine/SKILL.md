---
name: photo-engine
description: 给外部 AI 大脑使用的无头人像调色与修容引擎：原生 P6S 皮肤精修 + 面部轮廓/形体平顺，非破坏 EditStack、逐张定制调色与保护罩、全尺寸 EXIF 保留导出。落雪合成与自动去路人由 Agent 在引擎外完成；旧蒙版/雪花命令仅兼容维护。
---

# Photo Retouch Engine（瘦 Skill）

> 仓库：`photo-retouch-engine`（独立 Git 仓库，克隆到你本机的路径即为 `<REPO>`；示例用 `C:\dev\photo-retouch-engine`）　引擎版本 `0.1.0`　MCP 协议 `2024-11-05`
> 本 Skill 只写流程与纪律。**参数 Schema、数值范围、默认值一律用 `schema_get` 实时拉取**，不要凭记忆编参数。
> 装好后先调一次 `schema_get`；本文中的参数例子只是起点，以 Schema 为准。

## 1. 角色定位与边界

- **你（外部 AI）是大脑、眼睛和与用户对话的人**：你决定看不看、看不看得清、审美上选哪套方案。
- **引擎是手和尺子**：它做确定性的像素管线、客观指标、质量门和审批门禁，**不替你选审美方案，也不私自决定“用户满意”**。
- 引擎的核心定位是**给 Agent 使用的「调色 + 修容」专用工具**：核心只负责 `color` 与 `retouch`（`skin` → `contour` → `body_contour`），以及支撑它们的非破坏 EditStack、质量门、原生全尺寸导出与 EXIF 保留底座。
- **本引擎不负责落雪合成，也不内置自动去路人功能**；这两类场景化/生成式需求由 Agent 调用外部专用工具完成（去路人在调用本引擎之前，加雪等合成在引擎成片之后）。
- **落雪不进引擎**：本引擎不负责落雪合成；需要雪效时，Agent 在引擎成片之后调用外部专用工具。
- **自动去路人也不进引擎核心**：Big-LaMa 生成式清理在焦外人像背景上易产生暗影/白拱/结构扭曲伪影，不由本引擎内置自动去除。若需清理，请在进入本引擎之前，由 Agent 用外部专用工具完成并经视觉确认。
- 引擎不接任何云端 LLM/VLM API，核心管线无头运行。读图靠你所在客户端的视觉能力（DSH `read_image`、豆包工作读图/图片卡片）。仓库另附可选的 PySide6 只读监工窗口供用户人工监工（不参与决策、不写状态）。
  **若当前模型没有视觉能力，绝对不得声称“我已经看过预览图”**——要如实告诉用户：需要人工或带视觉的模型看图确认。
- **所有成片绝不覆盖原 RAW / 原图**；输出只能写到你指定的安全子目录（`export.image` 的 `out_dir`、`batch` 的 `out_dir`）。
- 受保护目录（黑名单）在任何输入前硬拒绝；`PHOTO_ENGINE_PROTECTED_DIRECTORIES`/local.yaml 只能追加，不能削减 `default.yaml` 的默认名单。遇到 `protected_path` 直接停止，不要换路径绕过。
- 未经用户明确授权，**不得**把本 Skill 复制安装到任何现有客户端技能目录（见第 9 节）。

## 2. 三种接入方式

### 2.1 MCP stdio —— 本地模式（默认推荐，无端口依赖）

```json
{
  "mcpServers": {
    "photo-engine": {
      "type": "stdio",
      "command": "{PYTHON}",
      "args": ["-X", "utf8", "-m", "photo_engine.mcp_stdio", "--mode", "local"],
      "env": {
        "PYTHONPATH": "{REPO}/src",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1"
      }
    }
  }
}
```

- 上面模板中的 `{PYTHON}` 换成你 Python 环境的解释器绝对路径（如 `<REPO>/.venv/Scripts/python.exe`），`{REPO}` 换成本仓库克隆后的绝对路径（正斜杠分隔）。通用 MCP stdio 三要素：`command` 是可执行文件，`args` 是启动参数，`env` 是子进程环境变量（`PYTHONPATH` 必填）。客户端如不用 `mcpServers` 容器字段，就把这三项填进它自己的 MCP 配置界面。
- 客户端若支持额外环境变量：`PHOTO_ENGINE_PROJECTS_DIR` 可改项目落盘目录（默认 `<REPO>\projects`），`PHOTO_ENGINE_RUNTIME_DIR` 改运行目录（默认 `<REPO>\runtime`）。
- 本地模式每个会话一个独立进程，stdin EOF 自动退出；stdout 已被 fd 级隔离，原生库日志只进 stderr。
- **正式修图优先用 `--mode local`**：只有这个模式下 `object_apply_cleanup`（兼容旧清理命令，非核心）在同一把项目锁/同一个 `state_token` 内原子完成；`--mode http` 下它是两步非原子操作，有并发状态竞争风险。
- **MCP 客户端超时**：`batch_propose` 等工具实测数十秒到约 95 秒以上，外部客户端的 `tools/call` 超时应设 **≥300 秒**，不要用默认 60 秒；服务端 helper 自己的超时是 3600 秒。单张全尺寸修容可能渲染更久（分钟级）。

### 2.2 MCP stdio —— 连接运行中的 daemon（多客户端共享缓存）

先起 daemon（只监听 `127.0.0.1:8765`，`GET /health` 免鉴权，其余请求要 `X-Photo-Engine-Token`）：

```powershell
& 'C:\dev\photo-retouch-engine\.venv\Scripts\python.exe' -X utf8 -m photo_engine.cli daemon start
```

然后把上面的 `args` 改成 `["-X", "utf8", "-m", "photo_engine.mcp_stdio", "--mode", "http"]`（`command` / `env` 不变）。
HTTP 模式会读 `daemon.json` 与 token 文件后转发给 daemon；`PHOTO_ENGINE_PORT` 可改端口（默认 8765）。

### 2.3 客户端没配 MCP 时：瘦 CLI 等价调用

```powershell
$Py = 'C:\dev\photo-retouch-engine\.venv\Scripts\python.exe'
$env:PYTHONPATH = 'C:\dev\photo-retouch-engine\src'
$env:PYTHONUTF8 = '1'; $env:PYTHONDONTWRITEBYTECODE = '1'; $env:PHOTO_CPU = '1'
# 参数先写 UTF-8 JSON 文件，再用 --params-file，避免 Windows 命令行双引号转义陷阱
$p = Join-Path $env:TEMP 'pe_retouch.json'
@{ project_id = 'p_xxx'; params = @{}; contour_preset = 'P6S_正脸柔塑B'; expected_state_token = '<最新 state_token>' } |
  ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $p -Encoding UTF8
& $Py -X utf8 -m photo_engine.cli call portrait.retouch --params-file $p --local
$LASTEXITCODE   # 0 成功；非 0 见第 8 节退出码
```

- stdout 永远只有**一个** JSON 信封（可 `json.loads` 整个 stdout）；日志在 stderr。先查 `$LASTEXITCODE`，再解析信封的 `ok` / `error.code`。
- 加 `--local` 可就地在本进程跑（不起 daemon）；默认走 HTTP，未起 daemon 时会自动拉起（`--no-auto-start` 禁止）。
- `--params-file` 的 JSON 必须是对象；可再叠 `--params '<json对象>'`（顶层浅合并，inline 覆盖）；`--expected-state-token '<tok>'` 写入 `params.expected_state_token`。
- 其他子命令：`schema [--command X]`、`daemon start|status|stop|health`。

## 3. 核心交互纪律（必须遵守）

1. 每次返回先看 `envelope["ok"]`；失败看 `envelope["error"]["code"]` 与 `message`/`details`。
2. 任何修改项目状态的调用后，**把返回的 `state.state_token` 保存下来**，作为下一次改栈调用的 `expected_state_token`。scratch 的旧 token 立刻作废。
3. `stale_state`（409/退出码 3）→ 先 `project_get` 取最新 `state_token`，核对现场后再重发；不要用旧 token 死试。
4. `busy`（409/退出码 3）→ 同一个项目已有渲染在跑。等几秒重试，绝不并发硬塞；不同项目各有独立锁，可以并行。
5. `warnings` 中若出现 `skin_protection` 低保护罩警告，必须重视并按建议调回（见第 5 节）。
6. `quality_gate_failed` / `distinctness_failed` → 质量门在保护你：换配方或降低强度，**绝不绕过同样参数的硬门**。
7. 不要伪造“用户已选”：`batch_approve` 的 `user_confirmation` 必须是用户真实原话。

## 4. 核心单张 SOP：`retouch → color`（按序，不跳步）

核心槽位语义已收敛为 **`retouch → color`**。新建核心项目**不要**再调用 `project.set_scene` 或 `snow.apply`，也不要加入旧的 `snow`/`cleanup` op；旧项目里已有的 `cleanup`/`snow` op 仍可被兼容渲染（非核心维护）。

1. **`project_open`**：`{source_path, metadata_source_path?, project_id?, max_working_side?}`。
   - `source_path` 是像素来源（RAW，或外部工具清理后的同尺寸干净底图）；工作边建议 1200–1600（只影响交互工作缓存与预览，**不影响成片像素**；成片默认 EXIF-upright 原像素）。返回 `original_dimensions`（真实原像素，不再为 null）、`state_token`、首图 `artifacts.preview`。
   - 如果 `source_path` 是外部工具生成的 JPG/PNG/TIFF（无 EXIF），传 `metadata_source_path: <原始 RAW/原图>`：画面/尺寸仍按当前底图（**绝不把外部小图放大到 RAW 原生尺寸**），EXIF/ICC/GPS 从该供体迁移，`exif_report.metadata_source_path` 如实记录。`export.image` 也可临时传同名字段覆盖。
   - 建议先做「外部去路人/清场」（可选）：在**进入本引擎之前**用外部专用工具处理，人工/视觉确认无明显暗影、涂抹或结构扭曲后，再以干净底图 + `metadata_source_path` 打开。
2. **自己看图 + `image_analyze`**：`{project_id}`。看直方图/裁切/肤色 Lab/人脸框与 `rules_advice`，再结合你看预览图的判断决定后续。
3. **`portrait_retouch`**：核心 P6S 原生修容，固定 `skin → contour → body_contour` 三子模块顺序。
   - `contour_preset` 默认 `P6S_正脸柔塑B`；原生注册的 4 套：`P6S_侧转脸顺线A`（3/4 侧脸，`lat_pct=0`）、`P6S_正脸柔塑B`（正脸柔塑，`lat_pct=0.018`）、`P6S_侧转脸顺线C`（3/4 侧脸略小 sigma）、`P6S_正脸柔塑D`（正脸）。无需任何 `PHOTO_ENGINE_LOCAL_CONFIG` / `P5_SOURCES_DIR` 环境变量；`schema_get().contour.whitelist` 是准。旧名 `P5_自然曲线精修` 只作别名映射到 `P6S_正脸柔塑B`（P5 暗影沟逻辑已废弃、不执行）。
   - `params` 新增参数级开关：`contour_enable: true`（面部外轮廓）、`body_enable: true`（肩颈躯干形体平顺）、`skin_enable: true`、`contour_amount: 0..1`、`body_amount: 0..1`。三个子模块可独立关闭：`contour_enable=false` 时皮肤精修仍生效、轮廓/形体不动。`face_slim / nose_slim / eye_enlarge / body_slim / normal_relight` 必须保持 0（硬拒，不是审美选项）。
   - 参考皮肤参数（逐张微调）：`blemish .44–.46`、`smoothing .50–.56`、`even_tone .60–.66`、`brightness -.006–+.020`、`dodge_burn .50–.56`、`under_eye .62–.72`、`feature_clarity .38–.40`、`hair_detail .24–.26`、`hair_finish .30–.32`、`cloth_finish .26–.28`、`body_skin_finish .34–.36`、`texture=1.0`、`identity_guard=1.0`、`semantic='mediapipe'`。
   - 必须读 `metrics.retouch_quality_gate.pass == true`（否则引擎直接 `quality_gate_failed`，绝不硬拗）；看 `metrics.retouch_submodules`（skin/contour/body_contour 的 enabled/applied）与 `metrics.retouch_report`（`outer_contour_sculpt.faces[*].feature_core_map_shift_px`、`jac_min/jac_max`、`chin_dv_pct_fw`、`governor_scale`，`body_curve_beauty`）。硬门：五官核心映射位移 ≤1e-4、雅可比全幅 [0.70,1.78]、下巴尖位移 ≤0.6% 面宽、检测人脸数不减、皮肤纹理能量比 0.80–1.25。看 `artifacts.detail` 面部局部对比确认下颌线自然、无变形。
4. **逐张定制调色（核心职责）**：先 `color.grade`（总线）或 MCP `color_apply` 的 `trial: true` 试算（不改栈、`state_token` 不变），**用视觉看 `preview` / `comparison` / `detail`**；满意后同参数 `color.apply` 正式入栈。
   - **不要给一套统一预设敷衍交付**：以 `porcelain_rosy` 等为骨架，逐张做 `grade_delta` + `regions_delta` 微调——分析这张的实际曝光、暗部、色温、肤色 Lab（`image_analyze` / `skin_lab_delta`），再决定冷暖和肤色修正。`preset_id: "porcelain_rosy"` 是净白微粉冷白方向（底稿增量 temperature -12→planned -2、saturation -4→12、contrast -5→-5）；`vital_cream_rosy` 是“微暖奶油环境 + 净白透粉”（底稿增量 temperature -7.7→planned +2.3、saturation -5.5→10.5、vibrance 0→0、contrast +9.5→+9.5；暖色橙/黄降饱和、冷色蓝/绿提饱和，肤色反向补冷），不再偏橘，肤色 Lab 微红润但 db ≤ +1.0。
   - 可传 `grade` / `regions`（绝对值）或 `grade_delta` / `regions_delta`（增量叠加底稿）；`skin_protection` 保持 0.72–0.76。先 `schema_get` 查可用键与范围。
   - 同一 token 下不同试算的 artifact digest 已含完整试算参数（preset/grade/grade_delta/regions/regions_delta/mode/strength + state_token），不会互相覆盖；请用返回的三个真实路径对比。
5. **`export_image`**：`{project_id, out_dir, metadata_source_path?, output_format: "jpg"|"tiff", filename?, overwrite?, export_max_side?, expected_state_token}`。默认按 **EXIF-upright 原像素**全尺寸导出（`scale=1.0`，不受 `max_working_side` 影响；`export_max_side` 可选长边上限 64–30000，只缩不放）。返回 `original_dimensions` / `output_dimensions` / `full_resolution` / `exif_report` / `metadata_source_path`；核验 `exif_report.ok == true`、orientation==1、GPS/ICC 保留、`source_unchanged == true`、`metadata_source_unchanged == true`（若用了供体）。给用户绝对路径与 EXIF 摘要。
6. **可选外部加雪（引擎之后）**：渲染导出后自行调用外部合成工具。是否加雪、窗后/前景/室内外差异、景深等都属 Agent 审美判断，**不在引擎代码与门禁内**；不要再调用 `snow.apply` 作为核心流程。

**旧兼容命令（非核心，可留旧项目）**：`object_prepare_masks` → 读 `mask_overlay` → `object_apply_cleanup`（MCP local 原子批准+清理）；`project_set_scene` + `snow_apply`（场景门禁 indoor/unknown 强制跳过）。这些仅向后兼容历史项目和旧批量文件，不再用于新单张核心 SOP；旧项目 render 仍会读历史 cleanup/snow op。

## 5. 调色与肤色实战要点（踩坑经验）

- **内置预设口径（`presets list` 的 `description` 同口径；读数值先分清「相对底稿增量」与「合并后 planned 终值」）**：
  - `cream_warm_base`（底稿绝对值）：全局 temperature +10 / tint +4 / saturation +16 / vibrance 0 / contrast 0 / exposure 0.36 / highlights -35 / whites 13；`regions.skin` temperature +2 / saturation +4 / exposure +0.08 / highlights -8；`regions.background` temperature -4 / saturation -10 / highlights -12；skin_protection 0.72。
  - `porcelain_rosy`（相对底稿增量 → 合并后 planned 终值）：grade_delta temperature -12→-2、tint -1→+3、saturation -4→+12、contrast -5→-5、exposure +0.03→0.39；`regions_delta.skin` tint +3→3、temperature 0→+2、saturation -4→0、exposure +0.04→0.12；`regions_delta.background` 无增量→沿用底稿 temperature -4 / saturation -10；`split_tone` 绝对值 highlights #eef2ff / shadows #254a80 / strength 16。
  - `vital_cream_rosy`（相对底稿增量 → 合并后 planned 终值）：grade_delta temperature -7.7→+2.3、tint +1.5→5.5、saturation -5.5→10.5、vibrance 0→0、contrast +9.5→+9.5、exposure +0.12→0.48、whites +8→21、highlights -3→-38、shadows +3→+3；`regions_delta.skin` temperature -11.2→-9.2、saturation -11→-7、tint +2.6→2.6、exposure +0.03→0.11、highlights -2→-10；`regions_delta.background` temperature +7→+3、saturation +8→-2、highlights +2→-10、tint +3→3（温和微暖奶油背景，不再用 -40 猛压冷或拉高饱和凑区分度）；HSL planned 终值 orange 饱和 -18 / 明度 +14、yellow -24 / +5、red -2 / +5、blue +20、green +30、cyan +20；`split_tone` 绝对值 highlights #ffe9c8 / shadows #3a5268 / strength 18；skin_protection 0.72。目标 da +0.5~+1.8 / db ≤ +1.0。
- `skin_protection` 保持底稿值（典型 `0.72–0.76`），**绝不为了“白”砍到 0.2**；它保护皮肤不被全局调色带偏。
- 白里透红 = `regions.skin` 的 `tint` 增量 `+3 ~ +4`（红润感）+ `hsl_delta.orange.saturation` 增量降 `4~8` 与 `hsl_delta.orange.luminance` 增量升 `4~6`（去橘增白）+ 微量肤色 `exposure` 增量提亮；同步看 `metrics.skin_lab_delta` 的 `da`（微红润，约 +0.5~+1.8）与 `db`（不得明显变橙黄，≤ +1.0）。
  **不要靠把全局 `orange.hue` 拉到负值来“去黄”**——会变成红脸蛋/珊瑚橘脸。
- 全局 `temperature` 往暖拉时会渗到皮肤：全局 `temperature` 增量为正时，在 `regions.skin.temperature` 给负补偿，这样“环境暖奶油但脸不橘”。`vital_cream_rosy` 2026-12-29 二轮收口：grade_delta.temperature `-7.7`（相对底稿增量）→ planned 终值 `+2.3`，`regions.skin.temperature` 增量 `-11.2` → planned 终值 `-9.2`；注意 `skin_protection` 只对全局调色做最多 25% 原图回混，`regions.skin` / `regions.background` 在其后叠加、不受保护罩保护。
- 多方案区分度靠**全局环境色温差 / 冷暖分离 / 对比度差**拉开 CIEDE2000（mean≥3.0，min≥1.5），不要靠降低皮肤保护或加重妆容硬凑；引擎 `batch_propose` 会做 `distinctness_report` 门禁。
- 单张 `color.apply` 的门槛与批量不同：批量用严格色差门（`enforce_grade_change=True`），单张试算/正式入栈若变化很小会有 warning；要更明显的妆容才动 `strength`。
- 冷白/暖白是审美选择不是对错：拿不准就把两套都提案，让用户看真实预览选；**看过再选**，不要凭 preset 名猜观感。

## 6. 外部协作顺序（必须在 SOP 中执行）

1. **可选，外部去路人/清场**：如果构图里有干扰路人且用户要求去除，先用外部专用工具清理，人工/视觉确认无明显暗影、涂抹或结构扭曲后，输出与原片同像素尺寸的干净底图，再以 `project.open(source_path=干净底图, metadata_source_path=原RAW)` 交给本引擎。**不要在引擎内调用 LaMa 硬清复杂路人**。
2. **本引擎核心：修容 + 调色**：按 P6S 规范做 `portrait.retouch`（皮肤/轮廓/形体）→ `color.grade`/`color.apply` → `export.image`，输出原生全尺寸 JPG 并核验 EXIF。
3. **可选，外部落雪等场景化合成**：落雪不属于本引擎职责。引擎成片之后，Agent 如需加雪，自行调用外部合成工具，并按空间物理与景深自行判断（窗后玻璃可配窗外雪+前景虚化雪；屋檐下雪在镜头前景、人附近少雪；开阔雪夜正常加雪；封闭室内不加雪）——这些判断属于 Agent 侧审美决策，**不写进引擎代码与门禁**。

## 7. 批量审批（旧工具，非核心维护；如需使用必须按状态机）

1. **`batch_propose`**：`{batch_dir, input_dir | image_paths, schemes: [2–4 套], scene_map?, representative_ids?, max_working_side?, preview_max_side?}`。**实测约 77–95 秒或更久**；MCP 客户端 `tools/call` 超时请设 ≥300 秒（默认 60 秒会把正常的长调用误判成超时）。
   - 每套 scheme：`{id, name, preset_id 或 grade/regions, retouch?, contour_preset?, snow?}`；id 只能用字母数字下划线连字符。
   - 返回 `preview_files`（含 `方案总览.jpg` 与各代表图的 before-after、面部统一细节对比图）、`schemes`、`distinctness`。
2. **在同一轮回复中把 `方案总览.jpg` 与面部/前后面板真实发给用户**：
   - **豆包工作**：用 `<RichMediaCard>` 图片卡片（本地绝对路径）。
   - **DSH**：用 Markdown 图片 `![方案总览](D:/正斜杠绝对路径.jpg)` 或 DSH 的 `present` 工具；**切勿在 DSH 输出 `<RichMediaCard>`**。
   - **发图同一轮禁止调用 `batch_deliver_previews` 与 `batch_approve`**；必须结束本轮回复，等待用户下一轮回复后再继续。
   - 如果模型没有视觉能力：如实说明“图已生成，需要你（或视觉模型）查看确认”，不得代看、代选。
3. **用户下一轮明确选定之后**：
   - `batch_deliver_previews`：`{batch_dir, confirmation, delivery_channel?}`。`confirmation` 必须如实写你实际发图的时间/渠道/文件；没先真实发图就不要调用。
   - `batch_approve`：`{batch_dir, scheme_id: <用户选的 id>, user_confirmation: <用户真实原话>, snow_scheme_id?}`。
     没有交付凭证 → `approval_required`；重复批准 → `approval_state_invalid`；哈希被改 → `manifest_mismatch`。
   - `batch_finalize`：`{batch_dir, out_dir? (缺省 "final"), resume: true, only?, output_format?, snow_scheme_id?, export_max_side?}`。逐张按 **EXIF-upright 原像素**出片 + EXIF 核验 + provenance；`original_dimensions == output_dimensions`、`full_resolution == true`。旧的 `snow_summary` 仅为历史批量兼容字段，非新核心 SOP 要求。兼容扩展（内部记录可选键，不进请求 Schema）：`job.images[i].metadata_source_path`（优先）或 job 级默认 `metadata_source_path` 非空时，finalize 的 EXIF 供体/核验用该路径；缺省或空串严格回落到 `im.source`；provenance 的 `source_path` 仍是像素源，`metadata_source_path` 记录供体。
4. **分批 / 中断 / 取消**：分批时传 `only`；中间报告 `partial: true`、`batch_status` 仍 `approved`；最后 `only=None,out_dir="final",resume=true` 汇总确认 `status=="completed"`。`batch_control action:"cancel"` 安全停止；重启同一 `out_dir`+`resume:true` 复用已核验文件。重新 `batch_propose` 会作废旧审批，必须重走发图→用户选→approve→finalize。
5. **自动化测试脚本 ≠ 真实外部 AI**：不得伪造用户确认。

## 8. 交付与核验清单（汇报前逐项核对）

- [ ] 最终成片目录绝对路径、张数；每张 `original_dimensions == output_dimensions`、`full_resolution == true`；`export_max_side` 不为空时如实说明非原尺寸
- [ ] 每张 EXIF 核验 `exif_report.ok == true`（Orientation==1、GPS 保留、`metadata_source_path` 正确、原图/供体 SHA 未变）
- [ ] `retouch_quality_gate.pass == true`；如有旧 cleanup/snow 才汇报其 summary；新核心项目不应有雪
- [ ] 预览文件路径（`preview` / `comparison` / `detail`）与用户选择依据；**自己看过或用视觉模型/用户确认**
- [ ] 没有伪造用户确认；没有覆盖原图；没有绕过质量门
- [ ] 若 `partial`、未全尺寸或被门禁拒止：明确写出“还不是全部完成/已知限制”

## 9. 错误码与 state_token 速查

| code | CLI 退出码 | 含义 / 你该做什么 |
| --- | --- | --- |
| `validation_error` / `unknown_param` | 2 | 参数错或缺 token：看 `details` 改正；用 `schema_get` 查字段 |
| `protected_path` | 2 | 受保护原始目录：停止，不要绕 |
| `stale_state` | 3 | token 过期：`project_get` 取最新再来 |
| `busy` | 3 | 同项目正在渲染：稍后重试，不并发 |
| `approval_required` | 4 | 先确认/交付再批准；蒙版先 approved |
| `quality_gate_failed` / `distinctness_failed` | 5 | 质量门未过：调参/换配方，不要硬拗 |
| `project_not_found` / `batch_not_found` / `daemon_not_running` | 6 | 检查 id / 先启动 daemon |
| `approval_state_invalid` / `manifest_mismatch` / `batch_cancelled` | 3 | 状态或哈希不对：重新走 propose→deliver→approve→finalize |
| `unauthorized` / `internal_error` | 1 | token 错 / 看 stderr 日志；导出失败看 `_failed_verify` 候选与 exif_report |

- `state_token` 由项目当前场景/分支栈/清理项哈希得到；**任何修改栈、scene、蒙版批准的调用后都会变**。
- MCP 通道上，除 `project_open`、`schema_get`、`engine_health`、`image_analyze`、只读工具外，改项目状态的工具**必须**带 `expected_state_token`，否则 `validation_error`。
- `batch_*` 工具不要求 state_token，靠自身 manifest/proposal/scheme 哈希与 approval_token 保护。

## 10. 安装说明（必须经用户确认）

- 本 Skill 的源文件在 `C:\dev\photo-retouch-engine\skills\photo-engine\SKILL.md`。**本仓库从不自动写入任何客户端技能目录。**
- 用户明确确认后，才可由用户（或按用户指示）复制整个 `skills\photo-engine` 目录到豆包工作用户技能目录或 DSH 技能目录；具体命令与路径见仓库 `README.md` 的「瘦 Skill 安装（需用户确认）」一节。
- 未经授权不要把 Skill 复制安装到现有客户端目录，也不要覆盖现有 `photo-grade-retouch` 技能。
- 安装前请确认 MCP 配置里的 `command` / `env.PYTHONPATH` 指向本仓库的真实路径。

## 11. MCP 18 工具 ↔ 总线命令速查（参数以 `schema_get` 为准）

| MCP 工具 | 映射 |
| --- | --- |
| `engine_health` | `engine.health`（`deep:true` 才跑模型哈希 doctor） |
| `schema_get` | `schema.get`（`command` 可空） |
| `project_open` | `project.open`（含 metadata_source_path） |
| `project_get` | `project.get` |
| `project_set_scene` | `project.set_scene`（旧兼容，非核心 SOP） |
| `image_analyze` | `image.analyze` |
| `object_prepare_masks` | `object.prepare_masks`（旧兼容，非核心） |
| `object_apply_cleanup` | 旧兼容：同一把锁内 approve_ids 批准 + `object.apply_cleanup` |
| `portrait_retouch` | `portrait.retouch`（原生 P6S skin→contour→body_contour） |
| `color_apply` | `trial:true` → `color.grade`；`trial:false` → `color.apply` |
| `snow_apply` | `snow.apply`（旧兼容，非核心） |
| `editstack_control` | action 分发：get/undo/redo/branch_create/branch_switch/branch_list/branch_delete/set_strength/toggle/reset/preview |
| `export_image` | `export.image`（全尺寸 EXIF-upright；可传 metadata_source_path） |
| `batch_propose` | `batch.propose` |
| `batch_deliver_previews` | `batch.deliver_previews` |
| `batch_approve` | `batch.approve` |
| `batch_finalize` | `batch.finalize` |
| `batch_control` | action=status → `batch.status`；action=cancel → `batch.cancel` |

完整协议（信封、错误码表、锁与状态机）见仓库 `docs\PROTOCOL.md`；决策记录见 `docs\DECISIONS.md`。

## 12. 可选：PySide6 只读监工窗口（用户明确要求时帮开）

- 仅当用户说“打开监工窗口 / 我要在旁边看进度”时才帮用户拉起；用**独立后台进程**启动，不要阻塞你的 SOP 步骤。
- 推荐启动命令（DSH / 豆包工作通用 PowerShell）：`Start-Process -FilePath "C:\dev\photo-retouch-engine\supervisor_gui\launch_supervisor.bat" -ArgumentList '--projects-path "<当前项目根目录>"' -WorkingDirectory "C:\dev\photo-retouch-engine"`。
- PySide6 装在共享 `.venv` 之外的独立目录（如 `D:\pydeps\pyside6`，其它机器用环境变量 `PHOTO_ENGINE_PYSIDE6_DIR` 指定）；若缺 PySide6，先按仓库 `README.md`「PySide6 监工窗口」一节指引用户安装到仓库外目录，**绝不往 `.venv` 装**。
- 窗口只读展示 EditStack、`state_token`、修容质量门、已有预览/对比图、批量审批进度与引擎进程，不跑模型、不改 `state.json`。
- **窗口不能替代你的发图与审批**：你仍须按第 4 / 7 节把预览真实发给用户并等用户在对话里选定；不能因为用户在窗口里看过图就自行调用 `approve`。
