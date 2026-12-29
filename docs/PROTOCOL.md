# Photo Retouch Engine 协议（PROTOCOL）

> 版本 0.1.0 · Phase 5 编写。任何入口（CLI / HTTP daemon / MCP stdio / Python）最终都落到同一个
> `photo_engine.bus.dispatch(command, params, ctx)`；协议不一致的地方就是 bug。

## 1. 入口

| 入口 | 形态 | ctx.transport |
| --- | --- | --- |
| 瘦 CLI | `python -m photo_engine.cli call <command> --params-file f.json [--params '{...}'] [--expected-state-token t] [--local]` | `cli` 或（经 HTTP）`http` |
| HTTP daemon | `POST /v1/call {"command": ..., "params": {...}}`，请求头 `X-Photo-Engine-Token` | `http` |
| MCP stdio | JSON-RPC `tools/call` → 18 工具映射 → 总线命令 | `mcp`（`--mode http` 时为 `http`） |
| Python | `from photo_engine.bus import dispatch` | 调用方自定义 |

- HTTP：`GET /health` 免鉴权（返回 `{ok, engine_version, pid, contour_preset_default}`）；其余所有 HTTP 请求
  必须带 `X-Photo-Engine-Token`，否则 401 `unauthorized`。`GET /v1/commands` 返回全部命令；
  `POST /v1/schema {"command": "..."}` 返回 Schema；`POST /v1/admin/shutdown` 优雅停机。
- 只读辅助命令：`project.list` 列出项目根下已持久化项目的摘要；`editstack.get` 是 `project.get` 的栈快捷入口
  （返回 EditStack 与 state_token）；`presets.list` 列内置配方；`render.preview` 重渲预览不改参数。
- CLI stdout 永远只有**一个** JSON 信封（`indent=2`）；日志全部在 stderr（fd 级 stdout 隔离）。
- MCP stdio 每行一个 JSON-RPC 2.0 对象（NDJSON），**严禁** Content-Length 头。

## 2. 统一信封（Envelope）

所有命令成功/失败都返回同构 JSON 信封：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `ok` | bool | 是否成功。调用方必须先看它 |
| `command` | str | 总线命令名（如 `color.apply`）；MCP 参数校验失败时是工具名 |
| `data` | object | 命令业务结果（project_id、ops、plan、报告等）|
| `metrics` | object | 客观指标：P6S 修容质量门/子模块/几何指标、色差、skin_lab_delta、旧 snow_report/cleanup_report 等 |
| `artifacts` | object | 产物路径：`preview` / `comparison` / `mask_overlay` / `detail` / `report` / `output_dir` |
| `state` | object | `{project_id, state_token, revision, branch, batch_id, batch_status}`，不适用字段为 null |
| `clamped` | array | 被夹紧的字段：`{key, requested, applied, min, max}`；空数组表示未被夹 |
| `warnings` | array[string] | 非致命提醒（如单张调色变化过小、quality_gate 被显式 override） |
| `elapsed_ms` | int | 服务端耗时 |
| `engine_version` | str | `0.1.0` |
| `error` | object \| absent | 仅失败时存在：`{code, message, details}`。`details` 结构随错误码变化 |

- `ok=true` 时没有 `error` 字段；`ok=false` 时 `data/metrics/artifacts` 可能为 `{}` 或诊断信息。
- HTTP 状态码：`ok=true` → 200；失败按 §3 错误码表映射。
- CLI 退出码：`ok=true` → 0；失败按 §3 映射。

## 3. 错误码表（全部 17 个）

| code | HTTP | CLI exit | 说明 |
| --- | --- | --- | --- |
| `unknown_command` | 400 | 2 | 未知总线命令（details.available_commands）；MCP 未知工具为 `unknown_command` + `details.available_tools`（18 个） |
| `validation_error` | 422 | 2 | 参数缺失/类型/范围不合法；MCP 缺 `expected_state_token` 也用它 |
| `unknown_param` | 422 | 2 | 出现 Schema 未声明的键（details.unknown_keys / allowed_keys） |
| `project_not_found` | 404 | 6 | project_id 不存在 |
| `batch_not_found` | 404 | 6 | batch_dir 不存在或不是本引擎 batch |
| `stale_state` | 409 | 3 | `expected_state_token` 与当前状态不符；details.state 给最新 state 摘要 |
| `busy` | 409 | 3 | 同项目/同 batch 已有渲染在跑（single-flight 非阻塞锁）；details.holder |
| `protected_path` | 403 | 2 | 命中受保护目录黑名单或非法输出目录（输出=原图目录、读受保护目录等） |
| `quality_gate_failed` | 422 | 5 | 质量门未过（P6S 修容门、调色 clip/饱和度门、色差门、EXIF 复核失败、旧雪花审计失败等） |
| `distinctness_failed` | 422 | 5 | 批量方案区分度未过（CIEDE2000 mean≥3.0, min≥1.5） |
| `approval_required` | 403 | 4 | 未批准就做批准后的动作（finalize 前无 approve；蒙版未 approved；无交付凭证） |
| `approval_state_invalid` | 409 | 3 | 审批状态不允许该操作（重复批准、非 awaiting_selection 时批准、重复交付等） |
| `manifest_mismatch` | 409 | 3 | 哈希绑定不一致（proposals / preview-manifest / schemes / 代表图 / 审批记录被改或源图变动） |
| `internal_error` | 500 | 1 | 未预期异常（details 含 error_type） |
| `unauthorized` | 401 | 1 | HTTP token 缺失/错误（常量时间比较） |
| `daemon_not_running` | 503 | 6 | daemon.json 缺失、连接被拒、/health 不可达、启动超时 |
| `batch_cancelled` | 409 | 3 | batch.finalize 因 CANCEL.requested 安全停止（details.report_path / remaining / counts） |

其它状态：`batch.status` 的 `batch_status` 枚举为 `awaiting_selection` → `approved` → `completed` /
`completed_with_errors`（报告里 `cancelled: true` 表示被取消的安全边界，job 状态仍为 `approved`）。

## 4. state_token 与锁语义

- **state_token** = `sha256(canonical_json({project_id, active_branch, branches, scene, cleanup_items}))` 的十六进制串
  （`tokens.STATE_TOKEN_FIELDS`）。改 EditStack（push/undo/redo/toggle/set_strength/branch/reset）、改 scene、
  改 cleanup_items（新增/批准蒙版）、调色入栈、修图入栈、雪花入栈后都会变。
- 返回信封的 `state.state_token` 是**调用后**的最新值，下一次修改项目状态的调用要把它作为 `expected_state_token` 传入。
- MCP 通道（区分 MCP 层的 `ctx.transport == "mcp"`）：以下命令**必须**带 `expected_state_token`，否则 `validation_error`：
  `project.set_scene`、`project.close`、`object.approve_masks`、`object.apply_cleanup`、`portrait.retouch`、`color.apply`、
  `snow.apply`、`editstack.undo`、`editstack.redo`、`editstack.set_strength`、`editstack.toggle`、`editstack.reset`、
  `editstack.branch`（除 `action="list"` 外）。`project_open` / `schema_get` / `engine_health` / `image_analyze` / 只读工具不需要。
  `batch_*` 工具不要求 state_token（靠自身的哈希绑定与 approval_token）。
- CLI：`--expected-state-token '<tok>'` 写入 `params.expected_state_token`，是否校验由命令本身决定。
- **stale_state**：缺失/不匹配时返回 409（CLI 3），`details.state` 是最新摘要；调用方先 `project.get` 刷新再重试。
- **busy / single-flight**：`project_write_guard(lock_key, lock_file, command)` = 进程内 `threading.Lock`（非阻塞）
  + 跨进程 `msvcrt.locking(LOCKFILE, LK_NBLCK, 1)`（Windows 文件锁，锁文件 `project_dir/BUSY.lock` 或
  `batch_dir/BUSY.lock`）。拿不到立刻抛 `busy`，从不等待；两个不同项目可并行（HTTP 端点是 `def`，在线程池里跑）。
  写 holder 诊断信息到 `<lock>.holder.json`。
- 锁的顺序固定：先拿锁 → 再 reload 并校验 token → 改内存态 → atomic 写盘（state.json 等带 `.bak` 备份）。
  失败时回滚内存态（例如修图质量门失败不会留下半个 op）。

## 5. EditStack 状态规则与槽位顺序

- 槽位顺序（`SLOT_ORDER`）：**`cleanup` → `retouch` → `color` → `snow`**。渲染按此顺序执行；
  resize 到目标（预览 max_side 或全尺寸）发生在 retouch 之后、color/snow 之前。
- **2026-12-28 核心定位**：本引擎是给 Agent 的「调色 + 修容」工具，核心单张 SOP 收敛为 **`retouch → color`**
  （`project.open` → `portrait.retouch` → `color.grade` → `color.apply` → `export.image`）。落雪与自动去路人**不在核心**：
  去路人在 `project.open` 之前用外部工具；加雪在 `export.image` 之后用外部工具。`cleanup` / `snow` 槽位仅为历史
  EditStack 兼容保留（旧项目仍能读取渲染）；新核心单张不调用 `project.set_scene` / `snow.apply`，不创建 snow op。
- 数据结构：`{active_branch: "main", branches: {name: {name, parent, ops: [...], cursor, created_at}}}`。
  - op = `{op_id: "op_" + 12hex, kind, label, params, strength: 0..1, enabled: bool, created_at}`。
  - `cursor` 是当前生效的 op 数量；`undo(steps)` 只移动 cursor，不删除；`redo(steps)` 前移；
    在 cursor 中间 `push_op` 会截断后面的 redo 尾巴。
  - 分支：`branch_create(name)` 从当前 active 分支的生效切片（`ops[:cursor]`）复制一个新分支并切过去；
    `branch_switch(name)`；`branch_delete(name)`（**不能删 main**，删 active 后回 main）；`branch_list` 只读。
    分支名不能为空、不能含 `/` 或 `\`，不能重名。分支名是 state_token 的组成部分，所以切换分支后 token 变化。
  - `set_strength(op_id, strength)`：超出 `[0,1]` 夹紧并写入 `clamped`（`ops.<op_id>.strength`）。
  - `toggle(op_id, enabled)`；`reset(confirm=true)` 清空当前分支（不 confirm → validation_error）。
  - 所有修改会重新渲染预览（除非 quality gate 失败 → 回滚）。
- **同槽位合并语义**（写死）：`portrait.retouch` / `color.apply` / `snow.apply` 若当前分支已有该 kind 的
  **最后一个 enabled op**，则**原地替换**它（不叠层变形）；没有则 push 新 op。`cleanup` 每次 apply 都 push 新 op
  （`params.cleanup_ids` 指定哪些蒙版）。`color.grade` 是 trial（不写 state、不动 token）。
  `object.apply_cleanup` 的 `trial=true` 也不入栈。
- `effective_stack_view()`：`{slot_order, cleanup_ops, retouch, color, snow}`，是渲染与预览的唯一输入。
  `color` 是多个 enabled 调色 op 的 `planned_grade` 深合并结果；`retouch` 带 `contour_preset` 与 `strength`。
- **原生 P6S retouch（2026-12-28）**：一个 retouch op 固定按序执行三个参数级独立子模块
  `skin`（官方 `retouch_professional` 皮肤精修）→ `contour`（仓库内 `retouch/contour_beauty.py`，P6S 语义外轮廓
  NW 凸组合回归 + 全局 α 雅可比治理）→ `body_contour`（肩颈躯干形体外轮廓温和平顺）。`params` 支持
  `skin_enable` / `contour_enable` / `body_enable`（bool，默认 true）、`contour_amount` / `body_amount`（0–1，默认 1）；
  旧几何键 `face_slim/nose_slim/eye_enlarge/body_slim/normal_relight` 仍强制 0。`metrics.retouch_submodules` 记录各子模块
  enabled/applied，`metrics.retouch_report` 记录 `outer_contour_sculpt.faces[*].{jac_min,jac_max,feature_core_map_shift_px,
  chin_dv_pct_fw,governor_scale,...}`、`body_curve_beauty`、`quality_gate.post_checks`（五官零映射 ≤1e-4、
  雅可比 0.70–1.78、下巴尖 ≤0.6% 面宽、detector faces 不减、皮肤纹理能量比 0.80–1.25）。
  `metrics.p5_geometry` 仅为旧字段别名（content 为 P6S `outer_contour_sculpt`）。
- **轮廓预设注册表**：`retouch/registry.py` 内建 4 套已验收 P6S profile（`P6S_侧转脸顺线A` / `P6S_正脸柔塑B` / `P6S_侧转脸顺线C` / `P6S_正脸柔塑D`），
  config 可用 `engine.contour.profiles: {Name: {...}}` 追加；`schema.get().contour` 返回 `whitelist`（全部已注册名）、
  `default_preset=P6S_正脸柔塑B`、`registry=native_p6s`、`legacy_aliases`。旧 `P5_自然曲线精修` 只作别名映射到
  `P6S_正脸柔塑B`，不执行旧 P5 暗影沟逻辑；无需外部 `P5_SOURCES_DIR` / `PHOTO_ENGINE_LOCAL_CONFIG` 即可用 P6S。
- 蒙版（cleanup_items）：`object.prepare_masks` 产出 `{id: "c_"+8hex, mask_path, mask_sha256, approved: false, label, ...}`，
  保存蒙版 PNG 与 `mask_overlay`（原图叠加红色半透明，蒙版外逐像素不变）。`object.approve_masks` 只能改 `approved`；
  `object.apply_cleanup` 要求 `cleanup_ids` 全部 `approved=true`，否则 `approval_required`（details 给未批准 id）。
  蒙版文件被改（sha 对不上）→ validation_error。Big-LaMa 清理对蒙版外像素逐位相等。
- **蒙版外围余量（2026-12-27 修订，P0-2）**：`object.prepare_masks` 默认 `expand_ratio=0.08`（框宽/高的相对比例，
    由 `effective_expand_ratio` 统一补默认）；`polygons_norm` / `mask_path` 未显式给 `dilate_px` 时自动
    `max(2, min(48, round(max(w,h)*0.006)))` 像素椭圆膨胀（800px 图约 5px）；纯 `boxes_norm` 默认 `dilate_px=0`。
    显式 `expand_ratio=0` 且 `dilate_px=0` 仍允许，但响应 `warnings` 带 `cleanup_mask_no_margin` 提示（不阻断），
    建议 `expand_ratio>=0.05` 或 `dilate_px>0`。`cleanup_item` 回显 `expand_ratio`、`dilate_px`、`effective_margin`。
    `mask_overlay` = 蒙版内红色半透明 + 2–3px 亮青绿边界线（erode 3×3 求 rim），蒙版外逐像素不变。
  - `cleanup_report.boundary_residue`：`{level: ok|suspected|unavailable, suspected, band_px, max_redness_excess_p95,
    ops:[{op_id, inner_pixels, outer_pixels, inner_redness_p95, outer_redness_p95, inner_outer_lab_distance, ...}]}`。
    取蒙版内/外各 `band_px` 像素环（≈0.6% 长边，夹在 3–24；800px → 5），比较 redness `R−max(G,B)` 的 p95：内环−外环
    = excess；`excess>=10` 且内环 p95≥15 → `suspected`，并追加 warning `cleanup_boundary_residue_suspected: ...`（只提醒，
    不阻断）。它只是“可疑红边”的客观提示，不是语义判定，不代替目检。
- 数值夹紧：所有数值参数经 Schema 的 ge/le 夹紧并回显 `clamped`；未知键必须 `unknown_param`（绝不静默吞掉）。
- 默认预设（`presets.list`）：`cream_warm_base`（底稿，皮肤保护 0.72）、`natural_clear_base`、
  `porcelain_rosy`（以 cream_warm_base 为底叠加 delta）、`vital_cream_rosy`（同）。`preset_id` 会自动展开完整
  `planned_grade` 绝对值，不需要外部先叠底稿。预设 `description` / `presets list` 中的数值统一标注口径：
  「相对底稿增量 → 合并后 planned 终值」（`grade_delta` / `hsl_delta` / `regions_delta` 是增量，其余是终值）。

## 6. MCP stdio 协议（协商版本集合 `2024-11-05`, `2025-03-26`）

- 传输：stdin/stdout 逐行 **NDJSON**；空行跳过；解析失败 → `{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Parse error"}}` 后继续读下一行。
- 有 `id` 且有 `method` → 请求；无 `id` → 通知，**绝不回复任何字节**（`notifications/initialized` 及任意自定义通知）；
  无 `method`（对端 response）→ 忽略；非 dict JSON → `-32600 Invalid Request`。
- 方法：`initialize`（**只回显服务端支持集合** `SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05","2025-03-26")` 内的 `params.protocolVersion`；不在集合内（如 `2025-11-25`、`1999-01-01`、空串、非字符串）一律回默认 `2024-11-05`，**不原样回显未知版本**；`capabilities.tools.listChanged=false`；
  `serverInfo.name="photo-retouch-engine"`，`version="0.1.0"`；`instructions` 提示先 `schema_get` 并回传新 state_token）、
  `ping` → `{}`、`tools/list` → `{"tools": TOOL_DEFS}`（固定 18 个，inputSchema 顶层 type=object，$ref 已展开）、
  `tools/call`。其它方法 → `-32601 Method not found: <method>`。
- `tools/call` 的 `params` 必须 dict 且 `name` 是 str；`arguments` 缺省 `{}`，传了非 dict → JSON-RPC `-32602`。
  - 工具级参数错误（未知键/类型错）→ **正常 result**，`isError=true`，`structuredContent` 是引擎错误信封。
  - 找到工具 → 映射总线命令 → `dispatch`（`--mode local` 进程内；`--mode http` 经 `client.call` 到 daemon）→ result：
    `{content: [{type:"text", text: <envelope JSON>}], structuredContent: <envelope>, isError: !ok}`。
    text 超过 24000 字符时给**不丢结论的**精简摘要：`ok` / `command` / `engine_version` / `state`（含 state_token）/ `error` / `warnings` / `clamped` / `artifacts` 原样保留；`data` 做有界摘要；`metrics` 换成 `{booleans: {点分路径→bool}, 各 gate/quality/snow_report/exif_report/boundary_residue/pipeline 有界摘要, _note}`——**每个 gate/pass 布尔值都在 `booleans` 里**（列表只看前 4 项、最多 600 条）；附 `metrics_truncated:true`。完整信封 JSON **额外写入磁盘**：项目调用写 `<projects_root>/<project_id>/previews/mcp_full_envelope_<sha12>.json`，批量调用写 `<batch_dir>/proposal-previews/mcp_full_envelope_<sha12>.json`（兜底 `<runtime>/mcp_full_reports/`），并在 text 顶层返回 `full_report_path`。**protocol 2024-11-05 或客户端不支持 structuredContent 时 text 仍自包含关键结论**；完整信封始终也在 `structuredContent`。
  - 未知工具 → result（不是 -32601），`isError=true`，`error.code="unknown_command"`，`details.available_tools` 为 18 个工具名。
- **stdout FD 级隔离**：入口最早执行 `install_stdout_isolation()`：复制原 fd1 作协议流 → fd1 与 Win32
  `STD_OUTPUT_HANDLE` 改指 stderr；之后所有帧只写 `proto_stream`。MediaPipe/LiteRT C++ 的 `INFO:` 只进 stderr。
  stdin EOF → 立即 exit 0（不在后台留线程）。`src/` 中除 `cli.py` 与 `mcp_stdio.py` 外不得有裸 `print(`。
- MCP 状态令牌规则：`ctx.transport="mcp"` 时，改项目的工具未带 `expected_state_token` → `validation_error`；
  MCP 层在 local 与 http 两种模式下都做同一预检（http 模式 daemon 的 ctx 是 `http`）。

### 18 个 MCP 工具（精确集合，测试断言相等）

| # | 工具名 | 映射 / 参数要点 |
| --- | --- | --- |
| 1 | `engine_health` | `engine.health`；`deep=true` 跑 doctor 模型哈希自检 |
| 2 | `schema_get` | `schema.get`；`command` 可空 |
| 3 | `project_open` | `project.open`（可传 `metadata_source_path`） |
| 4 | `project_get` | `project.get` |
| 5 | `project_set_scene` | `project.set_scene`（需要 expected_state_token） |
| 6 | `image_analyze` | `image.analyze` |
| 7 | `object_prepare_masks` | `object.prepare_masks`（需要 token） |
| 8 | `object_apply_cleanup` | 同一把锁内：`approve_ids` → approve_masks，再 `object.apply_cleanup(cleanup_ids)`；未批准且不在 approve_ids → approval_required；`trial=true` 不入栈 |
| 9 | `portrait_retouch` | `portrait.retouch`（原生 P6S `skin→contour→body_contour`；默认 `P6S_正脸柔塑B`，几何默认 0） |
| 10 | `color_apply` | `trial=true` → `color.grade`（不写 state，token 不变）；`trial=false` → `color.apply` |
| 11 | `snow_apply` | `snow.apply`（indoor/unknown 强制跳过） |
| 12 | `editstack_control` | action 分发：get / undo / redo / branch_create / branch_switch / branch_list / branch_delete / set_strength / toggle / reset（→ `editstack.*`） / preview（→ `render.preview`） |
| 13 | `export_image` | `export.image`（全尺寸 EXIF-upright；可传 `metadata_source_path` 覆盖供体） |
| 14 | `batch_propose` | `batch.propose` |
| 15 | `batch_deliver_previews` | `batch.deliver_previews` |
| 16 | `batch_approve` | `batch.approve` |
| 17 | `batch_finalize` | `batch.finalize` |
| 18 | `batch_control` | action=status → `batch.status`；action=cancel → `batch.cancel` |

（`--mode http` 下 `object_apply_cleanup` 的 approve_ids 因总线命令集固定为 31 个而改为两次 HTTP 调用，
状态一致但**非原子**；多客户端并发有状态竞争风险（另一客户端可能在两步之间改 state_token → stale_state）。
local 模式走 `handlers.mcp_object_apply_cleanup` 同一把锁/同一个 token 原子完成，**正式修图优先 `--mode local`**。）

**客户端超时**：`batch_propose` 实测约 77–95 秒（真实像素/模型/预览）；外部 MCP 客户端 `tools/call` 超时应设 **≥300 秒**，
不要用默认 60 秒。服务端 HTTP 客户端自身 `timeout=3600`。

## 7. 严格批量审批状态机

```
awaiting_selection --(batch_deliver_previews)--> awaiting_selection(has_delivery)
    --(batch_approve)--> approved
    --(batch.finalize partial: only 非空 或 out_dir != "final")--> approved(partial report)
    --(batch.finalize full ok: only=None, out_dir="final")--> completed
    --(finalize with errors)--> completed_with_errors
    --(batch_cancel / 处理中写 CANCEL.requested)--> batch_cancelled 异常，job 仍 approved，写 partial report
    --(重新 batch_propose)--> awaiting_selection（清空 approval/交付凭证）
```

| 步骤 | 前置 | 成功结果 | 违约错误 |
| --- | --- | --- | --- |
| `batch_propose` | 2–4 套 scheme；scene_map 合法；区分度门 | 写 `proposals.json`、`preview-manifest.json`、`schemes/*.json`、`方案总览.jpg`、`面部统一细节对比-*.jpg`；status=`awaiting_selection` | `distinctness_failed`（旧提案字节不变、staging 清理）、`validation_error` |
| `batch_deliver_previews` | status=awaiting_selection、未批准；confirmation ≥4 字且不含 self-test/fixture/模拟 | 记录 `preview_delivery{confirmed_at, confirmation, delivery_channel, manifest_sha256, proposals_sha256, proposal_run_id}` | `validation_error`、`approval_state_invalid`、`manifest_mismatch` |
| `batch_approve` | 必须有 preview_delivery；哈希全部仍匹配；scheme_id 存在；user_confirmation 非空 | approved、`selected_scheme_id`、`snow_scheme_id`、`approval_token`（64hex，仅落 job.json 本地）、`approval_record`；`batch.status` 只显示 `approval_token_sha256` | `approval_required`、`approval_state_invalid`、`manifest_mismatch` |
| `batch_finalize` | approved；approval_token 与 manifest/proposals/scheme 哈希全部匹配 | 输出到 `out_dir`（batch_dir 内相对安全目录，缺省 final）；逐张**原像素**渲染（默认 EXIF-upright 原分辨率；`export_max_side` 可限长边；`max_working_side` 不参与）+ EXIF 复核 + snow audit + provenance；partial 报告 `final-report-<slug>-partial.json`；全量成功写 `final-report.json`、status=completed | `approval_required`、`manifest_mismatch`、`batch_cancelled`、`quality_gate_failed` |

- 哈希绑定：`manifest_sha256`（preview-manifest.json 字节）、`proposals_sha256`（proposals.json 字节）、
  `scheme_digest = canonical_sha256(schemes/<id>.json 内容)`、`snow_scheme_digest`、代表图 before/after/detail/face_compare
  的 file sha256、overview sha256、代表图 source_sha256（需与磁盘当前文件一致）、`manifest_self_digest`。
- `batch_finalize`：`resume=true` 复用（file sha 匹配 + metadata 只读复核通过）；被篡改的输出版本会重渲；
  `only` 为 id 列表；`out_dir` 必须相对且留在 batch_dir 内，拒绝 `..`、绝对路径、隐藏/内部目录（schemes、proposal-previews、
  cache、previews）、受保护路径、等于源图目录；重复的 stem 自动加 `_img_id` 后缀。`snow_scheme_id` 必须与批准记录一致。
- `snow_summary`：outdoor 必须 `snow_enabled=true, snow_skipped=false`；indoor/unknown 必须 `snow_enabled=false,
  snow_skipped=true`（reason 如 `scene_indoor_skipped` / `scene_unknown_skipped`）；mismatch 非空或 `pass=false`
  → 本次 finalize 记 error `snow_gate_failed`。
- 审批原文：`confirmation` 长度≥4 且不得含 `self-test` / `fixture` / `模拟`；`user_confirmation` 非空且不得含
  `self-test` / `fixture`。自动化 E2E 脚本只能在临时沙盒用它，并如实写明“自动化验收”；真实外部 AI 必须等用户真实回复。

## 8. 场景门禁、质量门与色彩

- 场景：`scene ∈ {indoor, outdoor, unknown}`。`snow.apply`：indoor → `scene_indoor_skipped`（强制跳过）；unknown/未设 →
  `scene_unknown_skipped`；只有明确 outdoor 才可能 `snow.enabled=true`（`snow.enabled=false` 时是禁用/密度 0 等原因）。
  `snow_report.{enabled, skipped, reason, scene, seed, synthetic}`。
- 颜色质量门（`color.apply`）：`color_quality_gate` 检查 highlight_clip / shadow_clip / saturation_volume；
  未通过 → `quality_gate_failed`（details.failed_checks）；显式 `override_quality_gate=true` 才允许，并加 warning。
  单张 `color.apply` 不启用强制色差门（变化过小给 warning）；批量 `batch_propose` / `batch_finalize` 启用 `enforce_grade_change`。
- **P6S 修容质量门**：`portrait.retouch` 返回 `metrics.retouch_quality_gate.pass` 必须为 true，否则 `quality_gate_failed`
  且不入栈。报告字段：`metrics.retouch_report`（`outer_contour_sculpt.faces[*].{jac_min,jac_max,feature_core_map_shift_px,
  chin_dv_pct_fw,chin_disp_pct_fw,governor_scale}`、`body_curve_beauty`、`quality_gate.post_checks`）、
  `metrics.retouch_submodules`、`metrics.outer_contour_preset`；`metrics.p5_geometry` 为旧名别名（内容是 P6S）。
- 区分度（`batch.propose`）：`distinctness_report` 用 CIEDE2000；`pass = mean≥3.0 且 min≥1.5`（`distinctness.mean_delta_e00`,
  `min_delta_e00`, `per_image` 等），不过 → `distinctness_failed`。
- 导出 EXIF：`export.image` / `batch.finalize` 都调用 `preserve_metadata` + `read_metadata` 独立复核；
  返回 `exif_report{ok, orientation_ok, orientation_out, dimensions_ok, gps_ok, icc_ok, exif_sample_ok, failed_checks, ...}`；
  `ok!=true` → `quality_gate_failed`。
- **导出分辨率策略（2026-12-27 修订，P0-1）**：`export.image` 与 `batch.finalize` 默认不使用 `max_working_side`（它只影响
  `project.open` 的交互工作缓存与预览链路）。导出从源文件独立解码：非 RAW 按 EXIF Orientation 5/6/7/8 交换宽高后取
  **upright 原像素**（Orientation 归一为 1；`pipeline/decode.py: OUTPUT_SIZE_POLICY="upright_original"`，缓存在
  `cache/export/working_full.png`）；RAW 走本仓库 `pipeline/raw_decode.py` 的 darktable-cli 5.8 原生全尺寸解码
  （`<input> <output> --hq true ... --width N --height N --core --disable-opencl --conf ...`：`--width/--height` 必须在 `--core` 前）。
  `upright_dimensions(RAW)` 明确返回 None（绝不拿 PIL 的 160×120 IFD0 缩略图当原图）；`decode_to_working_png(raw,...,None)`
  不再有 6000 硬上限。实测 NEF 5600×3728 / 转正 3728×5600，Canon R7 原生解码阵列 6984×4660 / 4660×6984（不是 EXIF 视口 6960）。
  可选 `export_max_side`（64–30000，长边上限，只缩小不放大）→ `cache/export/working_<N>.png`。`export.image` 的 `data` 新增 `original_dimensions`（upright 原图）、
  `output_dimensions`、`full_resolution`、`export_max_side`、`output_size_policy`；`metrics.pipeline` 的
  `working_source="override"`、`working_dimensions`、`target_dimensions`、`max_side`。`batch.finalize` 每张报告带
  `original_dimensions` / `output_dimensions` / `output_size_policy` / `export_max_side`；报告顶层带 `output_size_policy`、
  `full_resolution`、`export_max_side`；`resume` 复用还要求旧 provenance 的 `output_size_policy` 与 `export_max_side`
  一致（旧版本记录不复用）。
- **metadata_source_path（2026-12-28）**：`ProjectOpenReq` / `ExportImageReq` 新增可选 `metadata_source_path`（只读 RAW 或原图供体）。
  画面像素尺寸严格按 `source_path` 的 upright 原像素（外部小图**不放大**到 RAW 尺寸）；EXIF 拍摄参数与 ICC/GPS 从供体迁移；
  `exif_report.metadata_source_path`、`data.metadata_source_path` 如实记录，另带 `metadata_source_sha256` 与
  `metadata_source_unchanged`。`export.image` 未传时沿用 project 打开时记录的供体，再否则 `source_path`。
  输出目录与目标文件不得等于 `source_path` 或供体本身。
- **project.open / state.json**：`original_dimensions` 始终写真实 upright 原像素（RAW 取 full darktable decode，不再为 null）；
  旧项目加载时若为 null 会只读探测 source 并回写（warning `original_dimensions_backfilled_from_source`）。
  state 另存 `metadata_source_path`（缺省 None）；`pipeline.PIPELINE_VERSION=photo-engine-pipeline-v3`。
- **FNumber 二次核验与失败保留（2026-12-28）**：`FNumber` 采用 EXIF 1 位小数舍入的精确比较
  `round(src,1)==round(dst,1)` 且 `abs(src-dst)<=0.051`（1.68179→1.7 通过；1.7 vs 1.8 仍失败）；`ExposureTime` 等其余字段仍严格。
  二次核验失败时不再删除已渲染候选：移动到输出目录 `_failed_verify/`，并写 `<name>.exif_report.json` 诊断；`EngineError.details`
  返回 `candidate_path`、`exif_report_path`、`exif_report`。StageCache 保留，重试无需重跑未变精修阶段。
- **启动解耦（2026-12-28）**：`bootstrap.external_modules()` 只 eager import 核心
  `color_engine / region_color_engine / retouch_engine / portrait_pro_engine / metadata_engine / io_utils`；
  `snow_engine`、`lama_engine`、`photo_workflow`、旧 P5 wrapper 全部改为命名空间 `__getattr__` 按需懒加载。
  `runtime_ext.assert_external_ready()` 只检查核心链。`ensure_bootstrap()` 不再要求 P5 文件存在，也不把 P5_DIR 注入 sys.path
  （仅旧 `ensure_p5_installed` 显式调用时才加入）。旧 `snow.apply`/`object_prepare_masks` 等仍可用（模块可导入时）。

## 9. 数值与 Schema 快照

- 所有数值键有明确范围（`ranges.py`），越界夹紧进 `clamped`；未知键 = `unknown_param`。
- `schemas/commands.schema.json` 是运行期 `build_schema_snapshot()` 的导出快照，测试断言字节级一致；
  改 Schema 后要 `python -m photo_engine.schemas --export schemas\commands.schema.json` 并提交。
- 用 `schema_get`（MCP `schema_get` / 总线 `schema.get`）实时获取权威 Schema、`ranges`、`presets`、`contour.whitelist`。
- 固定槽位顺序：`cleanup → retouch → color → snow`；**核心 SOP 只用 retouch → color**；默认 `contour_preset = P6S_正脸柔塑B`；
  默认 `preview_max_side=1600`。`vital_cream_rosy` 已校正（肤色 Lab da +0.5~+1.8、db ≤ +1.0、skin_protection 0.72）。
