# DECISIONS — 外部接口适配决策与环境实测记录

> 每条记录包含日期与源码行号证据；源码路径前缀：
> `SKILL_ROOT = C:\Users\<user>\AppData\Local\Doubao\User Data\Profile 7\.doubao\agent_mode\workspace\.user_skills\photo-grade-retouch`
> `P5_DIR = <P5_DIR>`

## D-001（2026-12-27）独立 `.venv` + `.pth` 只读挂载，pin httpx==0.27.2

- 系统基础 Python `C:\Users\<user>\AppData\Local\Programs\Python\Python312\python.exe`（3.12.10，自带 pip）创建
  本仓库 `.venv`；在 `.venv\Lib\site-packages\zz_pgr_readonly_runtime.pth` 写入单行
  `D:\tools\runtime_home\.venv\Lib\site-packages`，让 numpy/torch/mediapipe/cv2/fastapi 等重依赖从现有
  专用 venv 只读加载，不复制、不改动共享 venv。
- 只在新 `.venv` 安装 `pytest>=8,<9`、`jsonschema>=4.21,<5`、`httpx==0.27.2`。
- pin 原因：外部 `starlette==0.32.0.post1` 的 FastAPI `TestClient` 初始化内部 `httpx.Client(app=...)`，
  `httpx>=0.28` 移除了 `app` 参数（实测 `ENV_BOOTSTRAP_OK` 通过）。
- 绝不执行 `pip install -e .`（`pyproject.toml` 仅元数据声明）。

## D-002（2026-12-27）photo_workflow 只读事实（Phase 0 必读）

- `photo_workflow.py` L333–371 `doctor()`：返回 `packages`、`darktable_cli{path,ready}`、`exiftool{ready,path,version}`、
  `lama_backend="standalone_big_lama_jit"`、`tool_home`、`models{name:{ready,sha256_verified}}`、`gpu`、`comfyui`。
  `doctor()` 会验证模型 sha256，因此只在 `engine.health(deep=true)` / 启动自检时调用，常规健康检查不调用。
- `photo_workflow.py` L292–307 `decode_raw(source: Path, output: Path, max_side: int | None = None) -> None`：
  调 `darktable-cli <source> <output> --hq true --apply-custom-presets false --out-ext <output.suffix> --core --disable-opencl
  --conf plugins/imageio/format/jpeg/quality=94 [--width N --height N]`，`output` 不存在则 RuntimeError。
  **返回 None**，解码结果落在 `output`；输出后缀决定 darktable 输出格式（我们使用 `.tif`）。
- `photo_workflow.py` L310–330 `grade_for_record(scheme, record)`：解析 scene/image override 并计算 auto exposure。
- `photo_workflow.py` L179 `validate_output_subdir(job_dir, value, label="out_dir") -> str`：仅参考，不复用其 job 流程。

## D-003（2026-12-27）P5 轮廓一致性包装真实报告键（源码阅读）

- `_官方轮廓修容统一驱动.py` L90–97 `install_official_contour(preset_name, params_override, use_speedup)`：
  先 `install_full_consistency(...)`，再给 `ppe.retouch_professional` 包一层 memo cache
  （键=输入 sha1+规范化 overrides（face_slim/normal_relight 强制 0）+allow_restricted_research，FIFO 8 条），
  设置 `_contour_memo_cache_installed=True`。**缓存层会 `print` 到 stdout** → MCP/CLI 必须做 fd 级 stdout 隔离。
- `轮廓修容一致性安装器.py` L46–166：包装函数写回 `report["quality_gate"]`（键 `identity,texture,semantic,normal,
  change_budget,pass,post_checks`）、`report["identity_check"]`、`report["geometry"]`、
  `report["outer_contour_sculpt"] = srep`、`report["outer_contour_preset"] = ACTIVE_PRESET`、
  `report["mean_absolute_rgb_change"]`；设置 `_outer_contour_sculpt_installed=True`。
- `官方安全修图一致性包装.py` L82–186 `install_consistency_wrappers(use_speedup, extra_yunet_snow_protect)`：
  1) `_face_quality` 尺度归一（`_scale_norm_1800`）；2) 雪花 1600 参考画布归一（`_reference_canvas_norm`，
  包装 `pw.apply_snow` 但注意我们直接调用 `snow_engine.apply_snow`，所以需要在适配层确认雪花尺度一致性由谁负责——
  Phase 2 读取 `apply_snow` 源码后再定，见 D-010）；3) 可选 `pixel_speedup.install_patches(ppe)`。

## D-004（2026-12-27）P5 安装幂等

- `bootstrap.ensure_p5_installed()` 进程内只调用一次 `install_official_contour`（`_P5_INSTALLED` + 包装标记双重判定）。
- 运行期切换 preset 仅改 `轮廓修容一致性安装器.ACTIVE_PRESET` 全局，不重新包装。

## D-005（2026-12-27）Phase 0 实测报告结构（skimage astronaut, CPU）

- 调用：`install_official_contour(preset_name="P5_自然曲线精修", params_override={}, use_speedup=True)` 后
  `ppe.retouch_professional(rgb_f32, {"face_slim": 0.0, "normal_relight": 0.0, "identity_guard": 1.0})`。
- `detect_faces(astronaut)` 返回 1 张脸的关键点列表长度（每脸 468 点数组，不是 bbox）。
- `report` 顶层键：['body_geometry', 'body_geometry_applied', 'body_skin', 'clothing', 'config', 'detect_mode', 'elapsed_seconds', 'engine', 'face_boxes', 'faces', 'faces_detected', 'geometry', 'hair', 'identity_check', 'mean_absolute_rgb_change', 'normal_available', 'normal_relight', 'outer_contour_preset', 'outer_contour_sculpt', 'quality_gate', 'semantic_backend', 'semantic_crop', 'semantic_details', 'semantic_warnings']
- `report['quality_gate']`：{"identity": true, "texture": true, "semantic": true, "normal": true, "change_budget": true, "pass": true, "post_checks": {"feature_zero_ok": true, "jac_ok": true, "chin_ok": true, "detector_faces_ok": true, "energy_ok": true, "feature_core_map_shift_px_max": 0.0, "jac_min_all": 0.799, "jac_max_all": 1.3917, "chin_shift_pct_fw_max": 0.0, "skin_gradient_energy_ratios": [1.0002], "detector_landmark_drift_diagnostic": 0.00157}}
- `outer_contour_sculpt` 键：['engine', 'faces', 'faces_detected', 'faces_sculpted', 'faces_skipped', 'params', 'preset']
- faces[0] 指标：`{"jac_min": 0.799, "jac_max": 1.3917, "feature_core_map_shift_px": 0.0, "chin_dv_pct_fw": 0.0, "achieve_ratio": 0.9641, "faces_sculpted": 1, "outer_contour_preset": "P5_自然曲线精修", "srep_preset": "P5_自然曲线精修"}`
- 结论：报告以 `report['outer_contour_preset']` 与 `report['outer_contour_sculpt']['preset']` 记录实际预设名；
  质门以 `report['quality_gate']['pass']` 为准；`outer_contour_sculpt['faces']` 可能为空（无人脸/侧脸保护），
  此时不做横向 warp，质量门仍按规则给出结果。

## D-006（2026-12-27）Phase 0 基线快照期间发现外部并发写入（非本引擎）

- 首次基线 `scratch/baseline_integrity.json` 创建于 2026-12-27T13:30:02+08:00（05:30:02Z）。
- 随后校验发现 `P5_DIR\_粉润加量_离线预检.py` 的 sha256/mtime 发生变化（其 mtime 13:31:04；创建 13:28:20）。
  进程表显示 `D:\tools\runtime_home\.venv\Scripts\python.exe -X utf8 ...\_粉润加量_离线预检.py`（PID 49856）
  正在运行并由另一会话写入 `_粉润加量方案构建.py`（13:28:19）、`_粉润加量_离线预检.py`（13:31:04）。
- 本引擎从未写入 P5_DIR / SKILL_ROOT（所有写入均限 `<DEV_ROOT>\photo-retouch-engine` 内）；这是外部会话的并发产出。
- 处理：保留初始基线备份为 `scratch/baseline_integrity.phase0_initial.json`；等 P5_DIR 外部写入平静后
  重新采集正式基线（并在 DECISIONS 中记录新时间与依据）。Phase 6 只对稳定后的正式基线做零改动核验。


## D-007（2026-12-27）基线重采集（外部并发会话写入后）

- 13:35:25 后 P5_DIR 顶层再无外部写入（截至 13:54 已静默 >18 分钟，且无相关 python 进程），重新采集正式基线（baseline_revision=2，125 个文件）。
- 相对首次基线（baseline_integrity.phase0_initial.json，124 个文件）的差异只有外部会话的两项：
  `_粉润加量_离线预检.py` sha256 变化、新增 `_正式粉润加量P5驱动.py`（另 `_粉润加量方案构建.py` 已在首次基线内，未再变化）。
- SKILL_ROOT 的 SKILL.md / references / scripts / pycache 与 P5_DIR 的既有 .py 均无变化；本次改动全部来自外部会话。
- 正式 Phase 6 核验以 baseline_revision=2 为准；初始基线留档可审计。

## D-008（2026-12-27）region_color_engine 真实返回结构与 needs_labels 坑（Phase 2 实测）

- `apply_designed_grade` 返回 `(rgb, report)`；`report["regions"]` 是 **list**（每项 {"region","status","pixels",...}），
  不是按区域名 key 的 dict。实测 status 取值：`applied` / `missing_reported` / `disabled`（源码 L196-231）。
  引擎在 metrics 里同时给出 `color_report`（原始）与 `regions_status`（{region: status} 归一化映射）。
- 源码 L106 `needs_labels = bool(regions or subject_auto or explicit_skin_protection) and not all(name in external_masks for name in regions)`：
  当 `regions == {}` 时 `all(...)` 为 True → needs_labels=False，因此**仅传 skin_protection 而 regions 为空时**，
  保护罩报告 `skin_protection.status == "not_applicable"`（保护不会执行）。本引擎内置预设都携带 regions，
  实测 porcelain_rosy / vital_cream_rosy 的 `skin_protection={"amount":0.72,"status":"applied"}`。
  `test_skin_protection_076_vs_000_changes_skin_and_low_value_warns` 因此显式带上 `regions.skin`。
- 实测 `evaluate_color_quality` 默认阈值：highlight_clip_increase ≤ 8.0、shadow_clip_increase ≤ 5.0、
  saturation_drop_ratio ≤ 0.30；返回 `pass/checks/thresholds/before/after/highlight_clip_increase_pct/...`。
- `distinctness_report(renders)` 阈值 `min_mean_delta_e=3.0, min_scene_delta_e=1.5`（不可下调），返回 `pairs[*].per_image_delta_e00`。

## D-009（2026-12-27）Big-LaMa 清理适配（真实调用实测）

- `lama_engine.inpaint(rgb, mask)` 只回填 mask>0 的像素，但适配层仍强制
  `out = before*(1-m3) + inpaint*m3`（m3=mask/255 float）→ `quantize`（8-bit 网格）→ `out[mask==0]=before[mask==0]`，
  并在 cleanup 阶段用 `np.array_equal` 断言蒙版外逐像素完全一致（不是 atol 近似）。
- CPU 实测（PHOTO_CPU=1，800×727 工作图，120×220 红方块）：首次 LaMa 调用 10.2s（含 JIT 模型加载/推理），
  同项目第二次同 cleanup 集合（项目 cache/cleanup_<key>.png）命中 0.2s；清理后红方块中心 redness (R-max(G,B))
 254.0 → 48.68；undo 后像素回到清理前。（⚠ 历史值：旧 cleanup 版本；P0 整改后为 254.0 → 5.8744，见 D-020）
- 蒙版 SHA 绑定：apply 前重算 sha256_file(mask_path) 与登记的 mask_sha256 比对，不一致 → validation_error。

## D-010（2026-12-27）雪花阶段使用 pw.apply_snow（包装后）而非裸 snow_engine.apply_snow

- `snow_engine.apply_snow` 自身按 `scale=width/1600` 缩放；但 YuNet 侧脸补检与 1600 参考画布归一仅在
  `官方安全修图一致性包装.install_consistency_wrappers(extra_yunet_snow_protect=True)` 包装后的
  `photo_workflow.apply_snow` 上生效（包装内部调用 `orig_apply_snow`）。
- 因此 `pipeline/snow.py` 调 `ext.photo_workflow.apply_snow(rgb, cfg, seed, face_boxes)`（P5 安装后已被包装）；
  在 800px 实测返回键：`enabled,density,counts,seed,scale,synthetic,reference_canvas,protect_boxes_total,
  protect_boxes_yunet_extra`（+ 我们补 `skipped,reason,scene,strength,synthetic_note`）。
- 引擎硬门禁独立于 `skip_scene`：scene=indoor → `scene_indoor_skipped`；scene=unknown/空 → `scene_unknown_skipped`；
  skip_scene=[] 也不能绕过；只有 scene=outdoor 且 enabled!=false 且 density>0 才真加雪。
- seed = `snow_engine.stable_seed(f"{source_sha256}|snow_v1")`，预览/导出同 seed，两次渲染数组完全一致。
- 若 retouch 报告有 face_boxes 则按预览缩放比例传入；无 retouch 时对新图调 `ppe.detect_faces` 求包围盒传入。

## D-011（2026-12-27）retouch 报告与无人脸行为（真实像素实测）

- P5 包装后的报告：`quality_gate` 含 identity/texture/semantic/normal/change_budget/pass/post_checks；
  `outer_contour_sculpt` 含 engine/faces/faces_detected/faces_sculpted/faces_skipped/params/preset；
  `outer_contour_preset` 在顶层；`p5_geometry.faces[*]` 含 jac_min/jac_max/feature_core_map_shift_px/chin_dv_pct_fw/achieve_ratio。
- 1000×909 的合成人像（astronaut 760 放大 + 渐变底）：P5 门 pass=True；faces_detected=1；
  faces[0] 与 512 实测相同（jac_min=0.799, jac_max=1.3917, feature_core_map_shift_px=0.0, chin_dv_pct_fw=0.0, achieve_ratio=0.9641）。
- **无人脸**（700×467 暖色室内合成场景）：`ppe.retouch_professional` 正常返回，`faces_detected=0`，
  `quality_gate.pass=True`（outer_contour faces 为空），引擎按“保护性跳过几何”处理 → 返回 ok=true，预览可读。
- 适配层强制 `engine=professional, face_slim=0.0, nose_slim=0.0, eye_enlarge=0.0, body_slim=0.0,
  normal_relight=0.0, identity_guard=1.0`；外部非零几何参数/identity_guard≠1 直接 validation_error。
- `strength<1` 的线性混合后 `post_mix_strength` 记入报告；实测 0.5 强度像素差 / 全强度 ≈ 0.5。

## D-012（2026-12-27）metadata_engine 返回键名适配（Phase 2 实测）

- `preserve_metadata` 返回的是 `missing_exif_fields / missing_makernote_fields / missing_auxiliary_fields /
  missing_required_fields`（任务书 7.1 里的 `missing_exif` 等是简称）。`preserve_and_verify` 兼容两套键名。
- `read_metadata(*paths)` 返回 **list[dict]**（与传入路径顺序一致），不是单个 dict；适配层解包 entries[0], entries[1]。
- `exif_report` 实测：640×480 源图 EXIF Orientation=6 + GPS + Make/Model/DateTimeOriginal/ExposureTime/FNumber/ISO
  → 工作图/导出尺寸 480×640；preserve_metadata ok=True、Orientation=1、GPS/ICC 保留、missing_required=[]；
  源文件 SHA256 前后一致。无 GPS 源图导出后无 GPS 键，gps_ok=True；无 ICC 源图不伪造 ICC。

## D-013（2026-12-27）Phase 2 关键实测数值

- 合成人像（1000×909 工作图）`porcelain_rosy`：color_quality_gate pass=True；regions background/skin 均 applied；
  skin_protection amount=0.72 status=applied；512 冒烟时 skin_lab_delta dL=5.08 da=1.19 db=0.29。
- 区分度预检（portrait 1000 + warm_interior 900×600 + outdoor 900×600，pre-snow small_render）：
  porcelain_rosy vs vital_cream_rosy mean ΔE00=3.40271 ≥3.0，min_scene=1.67457 ≥1.5
  （per_image: outdoor 1.67457, portrait 4.21367, warm_interior 4.31988），pass=true。
- 保护罩对照（同一高饱和参数，皮肤区域）：skin_protection 0.76 vs 0.0 的平均 ΔE00 = 2.1696。
- ⚠（P0 整改前历史记录）预览(800)×导出(1000) 一致性：导出用 INTER_AREA 缩到 800 后与预览平均绝对差 0.861 /255（阈值 <4.0）。——导出分辨率策略已被 D-020 取代（默认成片为原像素）。
- 固定槽位通勤性：先调色后修脸 vs 先修脸后调色，最终预览像素最大差 ≤1/255（JPEG 重编码），语义一致。
- 雪花 indoor 跳过时渲染数组与无雪完全相等（np.array_equal）；outdoor density=1.2 像素改变，二次渲染逐像素相同。
- Phase 2 pytest：tests/test_retouch_p5.py + test_pipeline_pixels.py + test_snow_and_cleanup.py + test_exif.py
  合计 38 passed（151.33s，1 warning 为 torch.jit.load deprecation）；phase2_check pass=true。

## D-014（2026-12-27）Phase 2B 批量审批实现决策与实测

- `proposals.json` 存 **规范化方案数组**（每项 id/name/preset_id/grade/retouch/contour_preset/snow）；
  `proposals_digest = canonical_sha256(proposals_array)`，`proposal_digest` 取同一值（写入 PROTOCOL.md）。
  `scheme_digest = canonical_sha256(scheme_file_json)`；`manifest_self_digest = canonical_sha256(manifest 去掉自身字段)`。
  审批/终审校验 bind：manifest 字节 sha256、proposals 字节 sha256、scheme_digest、snow_scheme_digest、
  代表图 before_after/detail/face_compare 文件 sha256、overview sha256、每张代表图 source_sha256 与磁盘当前一致。
- staging 原子替换：先 `._staging_<run>` 全部生成；旧 `schemes/proposal-previews/方案总览.jpg/proposals.json/preview-manifest.json/面部统一细节对比-*.jpg`
  移入 `._backup_<run>`，再把 staging 项移入，最后写 job.json；失败回滚旧文件与旧 job 字节，并清理 staging/backup。
  经历 distinctness_failed 后旧提案字节完全不变（测试断言）。
- 图像 id 按文件名（casefold）排序赋 `img_0001...`：4 图夹具顺序 in03→img_0001（室内人像）、in04→img_0002（室内风景）、
  out01→img_0003、out02→img_0004。`scene_map` 可用 image_id 或文件名 stem；未知键直接 validation_error。
- 默认代表图：覆盖全部 scene 类别、轮转取、最多 7 张；本例 4 张全部为代表图。无脸代表图（img_0002）不生成
  `面部统一细节对比-img_0002.jpg`（manifest.face_compare_path=null），但 before-after 与总览照常生成。
- batch 内部缓存目录 `batch_dir/cache/`（working_<id>.png + stages/）跨 propose/finalize 复用；
  propose 实测约 34.5s（4 图×2 方案，800px，CPU），full finalize 17.5s（retouch 命中缓存、4 图调色+2 室外图加雪），
  resume 全命中 1.3s。resume 复用前用 verify_metadata_only（只读 read_metadata，不改文件）核验 EXIF/尺寸，
  不满足则重渲（手动涂黑一张输出 → 该张 reused=False 被恢复，其余 reused=True）。
- `batch.status` 的 data 中移除 `approval_token`，只保留 `approval_token_sha256`；明文 token 只在 job.json 本地。
- partial = only 非空 或 out_norm != "final"：报告 `final-report-<slug>-partial.json`，job.status 保持 "approved"；
  全量且无错 → `final-report.json` + status "completed"；有错 → "completed_with_errors"。
  cancelled → 报告 `final-report-<slug>-partial.json`（cancelled: true）且抛 `batch_cancelled`（HTTP 409 / CLI 3）。
- finalize 开始时清理残留 CANCEL.requested；每张处理前检查该标志，在安全阶段边界停止；每张完成后调用
  模块级 `batch.approvals.after_image_done_hook`（生产 no-op；测试 monkeypatch 写 CANCEL.requested 模拟取消）。
- snow_summary 判定：outdoor 必须 enabled=True/skipped=False；indoor/unknown 必须 enabled=False/skipped=True；
  实测 4 图 2 outdoor 全加雪 + 2 indoor 全跳过，mismatches=[]，pass=true。
- 审批原文校验：confirmation 长度≥4 且不得含 "self-test"/"fixture"/"模拟"（automated E2E 文案需如实写自动化验收说明）；
  user_confirmation 非空、不得含 "self-test"/"fixture"。
- Phase 2B pytest：tests/test_batch_approval.py 19 passed（165.73s）；phase2b_check pass=true。

## D-015（2026-12-27）Phase 3 daemon / CLI 实现与实测

- `create_app(config=None, port_for_shutdown=None, *, token=None, runtime_dir=None)`：runtime_dir 缺省用
  `paths.runtime_dir()`（读环境变量 `PHOTO_ENGINE_RUNTIME_DIR`，缺省 `<REPO>/runtime`）；token 缺省读取
  `daemon.token`（没有则 `secrets.token_hex(32)` 生成并原子写），显式 token / 环境变量 PHOTO_ENGINE_TOKEN 也可以，
  且会同步写回 token 文件供 client 读取。**除 GET /health 外全部路径**由 HTTP middleware 校验
  `X-Photo-Engine-Token`（`secrets.compare_digest`），失败 401 + 统一错误信封 `unauthorized`。
- 端点均为普通 `def`（Starlette 线程池）；`/v1/call` 把 `ctx={"transport":"http"}` 传给 bus；
  HTTP 状态码 = ok?200:error_http_status(code)（已实测 unknown_command→400, unauthorized→401,
  validation/unknown_param→422, stale_state/busy→409, project_not_found→404）。
- FastAPI RequestValidationError 自定义 handler 输出统一信封（`{"detail":...}` 永不外泄）：
  body 多未知字段→422 `unknown_param` + details.unknown_keys；缺 command / 参数类型错→`validation_error`。
  注意 FastAPI 的 RequestValidationError.errors() 不接受 include_url 参数（TypeError → 回退无参调用）。
- 单实例：`daemon.main` 在 uvicorn 启动前 `msvcrt.locking(daemon.lock, LK_NBLCK, 1)` 并持锁到进程退出；
  拿不到锁立即 stderr 报错并 exit 3（同 runtime 目录下同端口/不同端口都测过）。`--host` 非 127.0.0.1 → exit 2。
  `daemon.json` 原子写、退出时仅当 pid 匹配才删除；`/v1/admin/shutdown` 返回 200 后后台线程 0.2s 置
  `server.should_exit=True`，实测进程 10s 内 exit 0 且端口释放。uvicorn `access_log=False`。
- **Windows venv python.exe 是 launcher**：`subprocess.Popen([sys.executable,...])` 的 proc.pid 是 launcher，
  daemon 内部 `os.getpid()` 是不同的真实解释器 PID（两者为父子关系）。测试因此断言
  `daemon.json.pid == proc.pid or ppid == proc.pid` 且 `health.pid == daemon.json.pid`；stop 用 daemon.json 的 pid，
  并先验证 `psutil.Process(pid).cmdline()` 同时包含仓库路径或 `photo_engine.daemon.main` 且 name 是 python*.exe，
  才允许 terminate。绝不按进程名批量杀。
- `client.py`：所有本机 httpx 客户端 `trust_env=False`（防系统代理劫持 127.0.0.1）；HTTP 超时
  `httpx.Timeout(3600.0, connect=10.0)`。`ensure_daemon_started` 先 /health；若 daemon.lock 被占但 health 未通则轮询最多 30s；
  否则 Popen（CREATE_NO_WINDOW|CREATE_NEW_PROCESS_GROUP，stdout/stderr→runtime/daemon.log）并 0.25s 轮询 health，
  子进程提前退出时把 daemon.log 末尾 2000 字符写进错误。`stop_daemon` 先 POST shutdown，最多等 15s；
  仍存活才校验 cmdline 后 terminate。`daemon.json` 不存在时 stop 返回 already_stopped=true。
- `cli.py`：入口第一件事 `install_stdout_isolation()`（复制 fd1 为协议流，fd1 与 Win32 STDOUT 改指 stderr），
  所有结果通过隔离流写**一个 JSON 信封**（indent=2）。argparse 错误通过自定义 `ArgumentParser.error` →
  `validation_error` 信封 + exit 2（stdout 无 usage）。`call --local` 先 `bootstrap.ensure_bootstrap()` 再 bus.dispatch；
  默认经 HTTP（未传 --no-auto-start 时自动拉起 daemon）。`--params-file`（UTF-8）+ `--params` 顶层浅合并（inline 覆盖）；
  `--expected-state-token` 写入 params。退出码按 `errors.error_cli_exit`（2/3/4/5/6/1）。
- 实测 phase3_check（临时 runtime + 动态端口 7193）：daemon start 4.37s；HTTP client schema.get 6.1s（首次导入外部库）；
  CLI call over HTTP 2.79s；daemon status 2.80s；stop 3.38s（graceful）；stop 后 status exit 6；daemon.json 已删除。
- Phase 3 pytest：tests/test_daemon_api.py 12 个 + tests/test_cli.py 12 个 = 24 passed（134.86s）。

## D-016（2026-12-27）Phase 4 MCP stdio 实现决策与实测

- `photo_engine/mcp_stdio.py`：零第三方 MCP SDK；NDJSON（每行一个 JSON-RPC 2.0 对象），**不写 Content-Length 头**。
  入口 `main()` 第一步 `install_stdout_isolation()`（stdout_isolation.py：dup fd1 为协议流 → fd1 与 Win32
  STD_OUTPUT_HANDLE 改指 stderr），因此 MediaPipe/LiteRT 的 `INFO:` 等原生日志只进 stderr。
  协议流所有回复只走 `isolation.write_json_line`；`print(` 在 src 内除 cli.py/mcp_stdio.py 外零出现（AST 测试）。
- 固定 18 工具（名字排序 sha256 = a37745b3e8db8d98b590fadf04ed3637bc623f272005384fc571c49e8263d9d6）：
  engine_health, schema_get, project_open, project_get, project_set_scene, image_analyze, object_prepare_masks,
  object_apply_cleanup, portrait_retouch, color_apply, snow_apply, editstack_control, export_image,
  batch_propose, batch_deliver_previews, batch_approve, batch_finalize, batch_control。
  inputSchema 由 Pydantic 生成后递归展开 $defs/$ref（本项目模型扁平，无 $ref）。
- 请求/通知：有 id+method → 回复；无 id → 永不回复（notifications/* 与自定义 notifications 都测）；
  无 method（对端 response）→ 忽略；非法 JSON 行 → `{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Parse error"}}`
  并继续读下一行；非 dict JSON → -32600 Invalid Request。
- initialize 回显非空 params.protocolVersion 字符串（2024-11-05 / 2025-03-26 实测），未传回 "2024-11-05"；
  capabilities.tools.listChanged=false；serverInfo name=photo-retouch-engine。
- tools/call：params 非 dict / name 非 str / arguments 非 dict → JSON-RPC -32602；工具级参数错误（未知键、类型错）
  → 正常 JSON-RPC result（isError=true，structuredContent=引擎错误信封）；未知工具 → isError=true 的 unknown_command
  信封（details.available_tools 18 个），不是 -32601；未知 method → -32601。
  result.content[0].text = 完整信封 JSON；>24000 字符时给精简摘要（ok/command/state/error/clamped/warnings/artifacts/
  metrics 精简），完整信封始终在 structuredContent。
- MCP 的 expected_state_token 强制：MCP 层自己在 local 与 http 两种模式都预检（因为 http 模式 daemon 的 ctx 是 transport=http）；
  local 模式 bus 再检查一次。editstack_control 的 get/branch_list/preview 不需要 token；其余 action 需要；
  color_apply trial=true 走 color.grade（无需 token、不落栈）；object_apply_cleanup 也强制 token。
- `object_apply_cleanup` 的 approve_ids：**local 模式**由 handlers.mcp_object_apply_cleanup 在同一把
  project_write_guard 内一次校验 token、先标 approved 再 Big-LaMa 清理入栈（失败回滚内存态，批准也不落盘）；
  **http 模式**受 31 个总线命令集合限制，改为两次 HTTP 调用（object.approve_masks 用旧 token → 授权后取新 token →
  object.apply_cleanup），非原子但状态一致（已在 PROTOCOL.md 说明）。
- --mode http 通过 client.call 转发 daemon（httpx trust_env=False）；daemon 未运行 → isError 的 daemon_not_running 信封。
- 实测 phase4_check：18 工具、stdout 6 行 JSON-RPC 解析率 1.0、真实图片 project_open→image_analyze（500×333）ok、
  stdin EOF 到 exit 0 用时 0.281s、整体 11.72s（含外部库首次导入）。
- Phase 4 pytest：tests/test_mcp_stdio.py 15 passed（144.67s，含真实像素 retouch 走 MCP 与 batch_propose→approve 被拒）。

## D-017（2026-12-27）Phase 5 瘦 Skill / 文档 / 端到端冒烟

> ⚠ **历史记录（P0 整改前）**：本条 E2E 数字（elapsed 353.6s、旧 cleanup 数值、工作边 1200）已被 D-020 及重生成的
> `docs/E2E_REPORT.json` 取代。现行数字见 D-020。

- `skills/photo-engine/SKILL.md`：203 行（目标 180–320）；frontmatter `name: photo-engine`；含 10 章（角色边界、MCP local/http 配置、
  CLI 等价调用、核心交互纪律、单张 8 步 SOP、调色肤色要点、严格批量审批 SOP、交付核验清单、错误码速查、18 工具速查）。
  明确写“发图同一轮禁止 `batch_deliver_previews`/`batch_approve`，必须结束本轮，等待用户下一轮回复”；
  豆包工作用 `<RichMediaCard>`，DSH 用 Markdown 图片或 `present`，切勿在 DSH 输出 `<RichMediaCard>`；
  “若当前模型没有视觉能力，不得声称看过预览图”；未经授权不得把 Skill 复制安装到现有客户端目录。
- `docs/PROTOCOL.md`（统一信封、17 错误码 HTTP/CLI 映射、state_token 与锁语义、EditStack 槽位顺序
  `cleanup → retouch → color → snow`、18 工具表、批量状态机、质量门/雪花门）与 `README.md`（完整中文文档 + ASCII 架构图 +
  环境复现 + 环境变量 + daemon 启停 + CLI 示例 + 通用/豆包/DSH 的 MCP 配置 + 先确认再安装 Skill 的复制命令 + 测试方法 +
  审批状态图 + 保护红线 + 常见问题）。真实 DSH 技能目录已确认是 `C:\Users\<user>\.dsh\skills`
  （存在 photo-grade-retouch 等；**本仓库没有写入**）。
- `tests/test_skill_doc.py` 7 个测试：frontmatter/行数、关键词、同一轮禁 approve/发图规范、SKILL 的 MCP 配置 JSON 的
  command 与 env.PYTHONPATH 磁盘真实存在、PROTOCOL 的 18 工具名集合 == 运行时 TOOL_NAMES、全部错误码/枚举/槽位/全部 31 命令
  在文档中出现、README 关键条目。**7 passed**。
- `scripts/verify/phase5_e2e.py`（真实 subprocess，`--local` CLI 与 MCP stdio；全部产物在 `e2e_outputs/`，摘要写入
  `docs/E2E_REPORT.json` 26 KB）：**pass=true，elapsed 353.6s**。
  - Part A（15 个 CLI `--params-file` 子进程步骤，不 import 总线）：生成 Orientation=6+GPS+Make/Model+ICC 且右侧红方块路人的
    1100×1000 源图（`e2e_outputs/part_a/source/源片 人像EXIF路人.jpg`）→ project.open(max_working_side=1200) →
    set_scene(outdoor) → image.analyze(faces=1, luma_p50=74.59) → prepare_masks(passerby_boxes_norm) →
    approve_masks → apply_cleanup(outside_mask_unchanged=true, changed=26400 px) → portrait.retouch(P5_自然曲线精修，quality_gate pass，
    jac_min=0.7939, jac_max=1.4196, achieve_ratio=0.9856) → color.grade trial(vital_cream_rosy，state_token 不变，quality gate pass) →
    color.apply(同 preset，planned_grade == trial 的绝对值；含 regions/skin_protection 0.72 等 18 键) → snow.apply(outdoor,
    enabled=true) → 新建 indoor_check 分支 → set_scene(indoor) → snow.apply → enabled=false/skipped=true/reason=scene_indoor_skipped →
    切回 main → export.image 到 `e2e_outputs/part_a/delivered/源片 人像EXIF路人.jpg`（1100×1000，exif_report.ok=true，
    orientation_out=1，gps_ok=true，icc_ok=true，source_unchanged=true，独立 verify_metadata_only 复核 ok）。
  - Part B（真实 MCP stdio 子进程；5 张合成图：3 outdoor 人像 out01-03、1 indoor 人像 in01、1 indoor 无人脸风景 in02；
    `max_working_side=1200, preview_max_side=800`）：tools/list=18 → batch_propose(两套方案 A=porcelain_rosy / B=vital_cream_rosy，
    contour_preset=P5_自然曲线精修，scene_map 明确) 94.71s → distinctness pass（mean 4.22513，min 4.15442，per-image 4.15–4.32）→
    无脸代表 img_0002 (in02) 的 face_compare_path=null，其余 4 张有面部统一细节对比 → batch_deliver_previews（confirmation 如实写
    “自动化 E2E 测试脚本已…写出至 …preview_files_to_inspect.json … 执行状态机交付确认测试”；delivery_channel=phase5_e2e_script_sandbox）→
    batch_approve(scheme_id=A，user_confirmation=“沙盒自动化状态机测试选择方案A”) → batch_control status（不含明文 approval_token）→
    batch_finalize(out_dir=final, resume=true) → final-report.json：counts total=5 completed=5 errors=0，snow_summary
    outdoor 3/3 enabled、indoor 2/2 skipped、mismatches=[]、pass=true；5 张全部 metadata_ok 与 quality_gate_pass 为 true →
    batch_control status=completed。5 张源图 sha256 未变。输出在 `e2e_outputs/part_b/batch/final/`（in01,in02,out01,out02,out03.jpg）。
  - `docs/E2E_REPORT.json` 存 Part A/B 全部关键路径、指标、EXIF 摘要、snow_summary、distinctness、源图 sha256、预览清单
    `preview_files_to_inspect`（17 项）。`e2e_outputs/` 仍被 .gitignore 忽略（`git check-ignore e2e_outputs` 输出 `e2e_outputs/`）。
- 自动化验收与真实外部 AI 的职责区别：README「自动化验收脚本 ≠ 真实外部 AI」与 SKILL 第 6.7 条都写明——本 E2E 只在临时沙盒
  验证状态机代码，confirmation/user_confirmation 如实标注自动化；真实外部 AI 必须真实把预览发给用户并等用户下一轮回复，
  绝不允许代替用户确认。本脚本没有、也不会在真实用户对话中运行替用户做选择。
- 观察：E2E 运行期间外部并发会话又在 P5_DIR 顶层新增 2 个文件（安装器P6.py 14:47:41、轮廓曲线引擎V6.py 14:56:11），
  非本引擎写入 → 见 Phase 6 记录与 scratch/external_p5_delta.json。

## D-018（2026-12-27）Phase 6 最终核验记录

> ⚠ **历史记录（P0 整改前）**：156 passed / 813.51s 与旧 E2E 数字对应整改前快照；P0 整改之后的全量回归与
> 各 phase_check 重跑结果见 D-021。

### 全量回归
- 命令：`& $Py -X utf8 -m pytest tests -v --tb=short`（工作目录 = REPO，`PYTHONPATH=src`，`PHOTO_CPU=1`）。
- 结果：**`================ 156 passed, 10 warnings in 813.51s (0:13:33) =================`**，exit 0，0 failed / 0 skipped / 0 error。
- 分布：test_batch_approval 19 · test_bus_schema 20 · test_cli 12 · test_daemon_api 12 · test_editstack 19 ·
  test_exif 6 · test_mcp_stdio 15 · test_pipeline_pixels 14 · test_project_lock 14 · test_retouch_p5 8 ·
  test_skill_doc 7 · test_snow_and_cleanup 10 = 156（`pytest --collect-only -q` 同为 156）。
- 之前各阶段验收：phase0_check pass=true（Phase 0 时）；phase1_check pass=true；phase2_check pass=true；
  phase2b_check pass=true；phase3_check pass=true；phase4_check pass=true；phase5_e2e pass=true（353.6s，156 中已含其全部测试）；
  phase6_check pass=true（本记录写入并提交后运行）。

### 保护目录完整性（Phase 6 机器核验）
- 读取 `scratch/baseline_integrity.json`（baseline_revision=2，created_at 2026-12-27T13:53:50+08:00，**未改写**）。
- 125 个基线文件（SKILL_ROOT 的 SKILL.md / references / scripts、P5_DIR 顶层 .py）**全部存在、sha256 相等、mtime_ns 相等**；
  matched=125。
- SKILL_ROOT scripts/*.py=23 与 skill pycache *.pyc=0：与基线完全一致；P5_DIR __pycache__/*.pyc=0：与基线一致（无新增 pyc）。
- P5_DIR 顶层 *.py 从基线 95 → 97：**新增 2 个文件来自外部并发会话**（非本引擎）：
  `安装器P6.py`（14:47:41 出现）与 `轮廓曲线引擎V6.py`（14:56:11 出现，15:01:49、15:08:39 仍在被外部会话编辑）。
  - 本仓库从未写入 P5_DIR / SKILL_ROOT（全部写入在 REPO 与临时目录内；只读 import 且 `sys.dont_write_bytecode=True`）。
  - 证据与当前快照记录在 `scratch/external_p5_delta.json`（`external_additions.p5_top_py` 名单；因外部仍在编辑，仅以**文件名**作为已登记外部新增，不锁其哈希）。
  - phase6_check 判定：`p5_top_py_unchanged_or_documented_external` = true（baseline 95 + 2 个已登记外部新增 = 当前 97，无未登记的额外新文件、无缺失、无新增 pyc）。
  - 说明：因该外部新增，**严格按 rev2 基线重跑 phase0_check.py 会在 protected_sources_unchanged / p5_top_level_py_all_recorded 判 false**；
    这是外部并发写入的结果，不是本引擎改动。我们不修改 phase0_check 的严格语义、也不重采集 rev2 去掩盖差异；
    Phase 6 以“基线 125 文件全等 + 外部新增文件名登记 + 0 新增 pyc”给出结论。
- 静态红线：src/tests/skills/scripts 无 PySide6/PyQt5/PyQt6 import；NIKON/CANON 正式路径字面量只出现在
  configs/default.yaml（黑名单）、README.md（文档）、phase0_check.py（注释）、tests/test_batch_approval.py、
  tests/test_cli.py、tests/test_pipeline_pixels.py（黑名单拒绝测试）——共 6 个文件，无其它文件命中。
  `git rev-parse --show-toplevel` == REPO；<DEV_ROOT> 下唯一 git 仓库 = photo-retouch-engine。
- Schema：`build_schema_snapshot()` 与 `schemas/commands.schema.json` 逐项相等（live == snapshot）。
- git：branch main，HEAD 40 位 hash，`git status --short` 空，历史含 phase0..phase5 提交，LICENSE 含 MIT。
- 运行环境：`runtime/daemon.json` 不存在；psutil 扫描无 `photo_engine.daemon.main / mcp_stdio / photo_engine.cli` 残留进程，
  无本引擎进程在监听端口。测试全部用 tmp runtime + 动态端口。

### 未实现 / 待用户确认（诚实说明）
- 未做 PySide6 监工窗口（按约定后期再加；本期无 GUI）。
- 未创建 GitHub 远端 / 未 push（需用户确认仓库名与公开/私有；开发全程无远端操作）。
- 未自动把瘦 Skill 写入豆包工作/DSH 用户技能目录（需用户确认后按 README 命令复制）。
- 未实现 `object_detect_candidates` 自动文本找路人（MVP 主路径为外部 AI 看图给 `boxes_norm` / `polygons_norm` / `mask_path`）。
- **没有触碰、读取或使用用户两组 66 张正式照片（尼康 39 + 佳能 27）与线上 job**；所有像素测试只用宇航员图与合成图。
- 当前模型没有调用视觉读图；预览图/成片仅由客观质量门、像素指标与 EXIF 断言验证，肤色美感、轮廓自然度、雪花美观度
  仍需用户或带视觉的模型目检 `e2e_outputs/part_b/batch/方案总览.jpg` 与对比图。
- `docs/E2E_REPORT.json` 的 part_b.finalize.images 已在 Phase 6 补上 per-image snow_report 字段（同一次 E2E 的
  final-report.json 拷入，未重跑）；phase5_e2e.py 同步更新以后新跑会自带这些字段。

### 最终 E2E 关键数字（同 D-017，来自 docs/E2E_REPORT.json）
- Part A：P5 retouch quality_gate pass；jac_min 0.7939 / jac_max 1.4196 / achieve_ratio 0.9856；cleanup outside_mask_unchanged=true；
  color trial 不改 state_token；export 1100×1000，exif ok、orientation_out=1、gps_ok、icc_ok、independent recheck ok、source sha 未变。
- Part B：5 图（3 outdoor / 2 indoor，1 张 indoor 无人脸 → face_compare null），distinctness mean 4.22513 / min 4.15442 pass；
  finalize counts 5/5 completed errors 0；snow_summary outdoor 3/3 enabled、indoor 2/2 skipped、mismatches=[]、pass=true；
  5 张 metadata_ok + quality_gate_pass 全 true；batch_control status=completed。

## D-019（2026-12-27 15:20）Phase 6 审计期间外部并发 P6 写入继续（再次登记）

- 首次 phase6_check（15:19）发现 P5_DIR 顶层新增 `_P6方案构建.py`、`_正式P6驱动.py`（15:18:39/40），紧接又出现
  `_生成P5对比P6轮廓看板.py`（15:19:58）。进程表显示外部会话正运行 `_正式P6驱动.py propose --job ...`
  （PID 50696 / 51856，D:\tools\runtime_home\.venv + 系统 python）。
- 已把 5 个外部新增文件名（`_P6方案构建.py`、`_正式P6驱动.py`、`_生成P5对比P6轮廓看板.py`、`安装器P6.py`、`轮廓曲线引擎V6.py`）
  登记到 `scratch/external_p5_delta.json` 并重跑 phase6_check。**baseline_revision=2 的 125 个文件仍全部 sha256/mtime 不变**、
  无新增 pyc。D-018 中“新增 2 个”的统计以本条为准（外部会话仍可能在审计后继续新增/编辑这些外部文件）。
- 不修改 baseline rev2、不改写 phase0_check 的严格语义；phase6_check 的结论基于：
  baseline 125 文件全等 + P5 顶层新增仅限已登记的外部文件名 + 0 新增 pyc。

## D-020（2026-12-27 16:35 评审整改 P0-1/P0-2）导出默认 EXIF-upright 原像素、清理蒙版余量与边界残留指标

> **编号订正（2026-12-27 18:00，D-022）**：本条与 D-021 初审记录曾把评审单项误写成 P1-4（导出）与 P1-3（蒙版/残色）；
> 按评审单正确编号应为 **P0-1 = 全尺寸导出**、**P0-2 = 蒙版余量/描边/边界残色/E2E Part A**，
> **P1-3 = 基线+junit 收口**、**P1-4 = MCP 版本与 text 完整性**、**P2 = 文档/脱敏/E2E 报告**。以下各小节标题已就地订正，实测数字不变。

> **生效中**：`photo-engine-pipeline-v2`、cleanup `big-lama-protected-v2`。D-009/D-013/D-017/D-018 中与
> 导出分辨率、清理蒙版默认值、E2E 数字有关的旧记录都是 P0 整改之前的**历史实测**，已被本条与重生成的
> `docs/E2E_REPORT.json` 取代（旧条目已就地标注）。
> **D-022 更新**：本条是中间状态；最终 E2E `elapsed_seconds=311.2`（新增边界环带/4× 角图/visual_inspection）
> 与 169 tests 的全量回归见 D-022 与当前 `docs/E2E_REPORT.json`；本条的 372.5s 与 D-021 的 163 passed 不再作数。

### 发现的缺陷与根因
- 旧 `export.image` 用 `project.working_cache_path`（`project.open` 的 `max_working_side`，默认 1600）作为导出工作图，
  又传 `render_project(max_side=None)`，于是**导出像素 = 预览工作缓存像素**。实测：1100×1000 的源图以
  `max_working_side=320` 打开后导出得到 320×291，而返回的 `width/height` 就是 320×291——对外却称“全尺寸”。
  本书的承诺是导出全尺寸 JPEG/TIFF；这是交付缺陷。
- 旧 `batch.finalize` 同样直接用 `proposals.ensure_working` 的 `max_working_side` 工作图（默认 1600）。
  旧 E2E 用 `max_working_side=1200` 跑 1100×1000 合成图，因而 1100 宽没有触发降采样，缺陷未被旧 E2E 暴露。
- 清理蒙版旧默认 `expand_ratio=0`：蒙版紧贴物体框边，LaMa 在边界处混回原像素，可能留下红边；旧报告只有
  “蒙版外逐像素不变”，不是红边的指标，无法客观发现。

### P0-1 导出与批量成片默认 = EXIF-upright 原像素
- `pipeline/decode.py`：`EXPORT_WORKING_VERSION = "upright-original-v1"`、`OUTPUT_SIZE_POLICY = "upright_original"`；
  `upright_dimensions(source)` 用 PIL 读取 Orientation（5/6/7/8 交换宽高）；`export_working_paths()` /
  `prepare_export_working(source, project_dir, export_max_side=None)` 从**源文件**重新解码到
  `<project>/cache/export/working_full.png`（显式 cap 时为 `working_{cap}.png`），meta 校验 version + 源 sha +
  cap + PNG sha 后复用。RAW 仍先 `photo_workflow.decode_raw`（无 cap 时 decode_cap=30000），
  非 RAW 用 `color_engine.read_rgb(source, max_side=max(upright) 或 cap)`；解码结果大于原转正尺寸 → internal_error。
- `schemas.py`：`export.image` 与 `batch.finalize` 新增可选 `export_max_side`（int，64–30000）。`None` = 原像素；
  显式 cap 只缩不放（cap 大于原图时输出原图，`full_resolution=true`）。
- `export/exporter.py`：改用 `prepare_export_working` → `render_project(max_side=None, working_png_override=...)`；
  data 新字段 `original_dimensions / output_dimensions / full_resolution / export_max_side / output_size_policy`
  （`width/height` 仍为实际输出像素；`full_resolution = original_dimensions == output_dimensions`）。
  质量门语义未变（导出本身用 enforce_color_gate=False，批量 finalize 仍强制 color/snow 门与 EXIF 核验）。
- `batch/approvals.py`：finalize 每张图用 `prepare_export_working(im["source"], cache_dir, export_max_side)` 重新
  解码全尺寸工作图；provenance 与报告（顶层与每张 image）记录 `output_size_policy/export_max_side` 及
  `original_dimensions/output_dimensions`；resume 复用条件加入旧记录 `output_size_policy == "upright_original"`
  且 `export_max_side` 相同（换 cap 不复用旧文件）。`max_working_side` 现在**只**影响交互预览/工作缓存。
- 全尺寸重跑：cleanup 蒙版 PNG 由 `cleanup.run_cleanup_stage` 以最近邻放大到该工作尺寸（既有行为）；
  retouch / color / snow 都在导出工作图上重新执行（哈希缓存会重新计算）。

### P0-2 清理蒙版默认余量
- `pipeline/masks.py`：`DEFAULT_EXPAND_RATIO = 0.08`（`effective_expand_ratio` 在未传时为 0.08）；box 以 bbox 中心
  向外扩 `bw/bh * ratio`。新增可选 `dilate_px`（显式值优先；未传时 `polygons_norm` / `mask_path` 自动
  `max(2, min(48, round(max(w,h) * 0.006)))`，纯 boxes 自动膨胀为 0，靠 expand_ratio）。
- 当 `expand_ratio <= 0` 且 `dilate_px <= 0` 时 `warnings` 追加 `cleanup_mask_no_margin: ...`（仅提醒，不阻止）。
- 800×727 上的实测（`tests/test_export_resolution.py`）：passerby 框在默认值下蒙版 x 范围在左右各多出 ≈8% bbox 宽度，
  mask 像素数 > 原框；显式 `expand_ratio=0, dilate_px=5` 时 x 边界外扩 5px；polygons 自动 `dilate_px == max(2, ...)`。

### P0-2 边界红色残留指标（启发式，不硬失败）
- `pipeline/cleanup.py` `boundary_residue_check(before, after, mask)`：对 `mask>0` 的内环与刚好外侧等宽
  outer band（`band_px = max(3, min(24, round(max(H,W) * 0.006)))`，用 distanceTransform）计算
  `redness = R - max(G,B)`（0–255）的 p95：`inner_redness_p95 / outer_redness_p95 / redness_excess_p95`、
  `before_inner_redness_p95`，以及 `inner_outer_lab_distance`。`level="suspected"` 当
  `excess >= 10.0 且 inner_p95 >= 15.0`；否则 `ok`；全图蒙版或没有环时无条目。
- 每个 op 的 `report["ops"][i]["boundary_residue"]` 带该指标；顶层
  `report["boundary_residue"] = {level(suspected|ok|unavailable), suspected, band_px, max_redness_excess_p95, ops, warnings}`；
  `suspected` 时 `warnings` 追加 `cleanup_boundary_residue_suspected: ...`（**不是失败门**，不拒绝渲染）。
- 真实 LaMa 800×727 实测（`tests/test_snow_and_cleanup.py`）：`boundary_residue.level="ok"`，
  inner p95=9.0、outer p95=10.0、excess=-1.0；清理后红方块中心 redness **254.0 → 5.8744**（旧 D-009 的 48.68 是旧版本
  指标部署前的数字，已作废）。合成红带测试：inner=255/outer≈0 → `suspected`，excess==inner−outer。

### P0-1/P0-2 后测试与 E2E（可复现的数字）
- 新 `tests/test_export_resolution.py` **7 passed**（20.69s）：覆盖 1100×1000 源图以 320 工作边打开后默认导出仍是
  1100×1000；`export_max_side=400` → 400×364 且 `full_resolution=false`；cap 大于原图不放大；cap 10 → validation_error；
  蒙版默认余量 / 无余量 warning / 显式 dilate；多边形自动膨胀；红边指标。
- `tests/test_batch_approval.py` **19 passed**（286.67s）——finalize 后逐张断言
  `original_dimensions == output_dimensions == PIL size`（1100×1000 或 900×600），policy 字段齐全。
- `tests/test_exif.py` 6 passed；`tests/test_snow_and_cleanup.py` 10 passed（数字如上）。
- `docs/E2E_REPORT.json` 重生成（`scripts/verify/phase5_e2e.py` 新增 export_policy / 逐图尺寸断言）：
  **pass=true，elapsed_seconds=372.5s**。
  - Part A（15 步 CLI）export_policy：`output_size_policy=upright_original`、`full_resolution=true`、
    `export_max_side=null`、`original_dimensions=output_dimensions=[1100,1000]`、`pipeline_version=photo-engine-pipeline-v2`、
    `working_source=override`、`open_working_dimensions=[1100,1000]`（open 的 max_working_side 仍是 1200，未影响成片）；
    P5 jac_min=0.794 / jac_max=1.4194 / achieve_ratio=0.9856；cleanup changed_pixels=35785；EXIF ok（独立复核）。
  - Part B（MCP stdio，5 图 2 方案）：proposal 76.64s；distinctness mean 4.22513 / min 4.15442（pass，与旧值相同：
    该步仍在 1200 工作图上做方案预览，不受导出修复影响）；finalize counts total=5 completed=5 reused=0 rendered=5 errors=0；
    snow_summary outdoor 3/3 enabled、indoor 2/2 skipped、mismatches=[]、pass=true；
    每张 `original_dimensions == output_dimensions`（img_0002 为 900×600，其余 1100×1000），metadata_ok/quality_gate_pass 全 true。
- 全量回归与各阶段 `phase*_check.py` 重跑结果见 D-021。

### 文档同步
- `PROTOCOL.md` §5（蒙版默认余量 + 指标）、§7（batch_finalize 字段）、§8（导出分辨率策略整段）；
  `skills/photo-engine/SKILL.md` step 1/4/8、batch_finalize 与 §7 清单；`README.md` 导出分辨率 blockquote。
- 边界（未做/不承诺）：RAW 无 cap 时 decode_cap=30000，darktable 的实际解码尺寸与内存取决于外部引擎；
  TIFF 输出仍是 8-bit RGB；不新增任何对 Nikon/Canon 正式目录的读取。

## D-021（2026-12-27 17:08）P0-1/P0-2 整改后复验（Phase 6 复验）

- **全量回归**（`& .venv\Scripts\python.exe -X utf8 -m pytest tests -v --tb=short`，`PYTHONPATH=src`，
  `PHOTO_CPU=1`，工作目录 = REPO）：**`163 passed, 10 warnings in 1002.71s (0:16:42)`**，exit 0，0 failed / 0 error / 0 skipped。
  分布：test_batch_approval 19 · test_bus_schema 20 · test_cli 12 · test_daemon_api 12 · test_editstack 19 ·
  test_exif 6 · **test_export_resolution 7（新增）** · test_mcp_stdio 15 · test_pipeline_pixels 14 · test_project_lock 14 ·
  test_retouch_p5 8 · test_skill_doc 7 · test_snow_and_cleanup 10 = 163（`pytest --collect-only -q` 同为 163）。
  - 第一遍全量 162 passed / 1 failed：`tests/test_pipeline_pixels.py::test_preview_vs_export_consistency` 仍断言旧语义
“导出被 max_working_side=1000 缩成 909×1000”。按 P0-1 把断言改为 upright 原像素 `(1000, 1100)`，并补
    `original_dimensions/output_dimensions/full_resolution/output_size_policy/export_max_side` 断言；单测重跑通过
    （`PREVIEW_EXPORT_MEAN_ABS_DIFF_0_255 1.0603`，阈值仍 <4.0，未放宽），再全量 **163 passed**。
- **各阶段 phase check 重跑（P0 整改之后同一代码）**：
  - phase1_check **pass=true**（8/8 checks；worker exit 0，内嵌 pytest 53 passed in 20.41s；43s）
  - phase2_check **pass=true**（9/9 checks；真实 LaMa outside-mask 不变、P5 quality_gate pass、porcelain_rosy gate pass、
    outdoor snow enabled、indoor skipped、export exif ok、source sha 未变；118.4s）
  - phase2b_check **pass=true**（propose_ok/distinctness_pass/deliver_ok/approve_ok/status_redacts_plaintext_token/
    finalize_completed=completed/snow_summary_pass/all_metadata_ok/source_sha_unchanged/resume_all_reused 全 true；
    4/4 completed，snow outdoor 2/2 enabled、indoor 2/2 skipped、pass=true；147s）
  - phase3_check **pass=true**（fresh runtime + 动态端口 9862：daemon start → HTTP schema.get → unauthorized 401 →
    CLI call over HTTP → daemon stop）
  - phase4_check **pass=true**（18 tools，tools_names_sha256 `a37745b3e8db8d98b590fadf04ed3637bc623f272005384fc571c49e8263d9d6`；
    真实图片 project_open→image_analyze；stdout 隔离）
  - phase5_e2e **pass=true**（见 D-020；372.5s）
  - phase6_check **pass=true**（exit 0，29/29 checks 全 true，2026-12-27 17:10:59 于提交 `09019f3` 上运行；
    见下“Phase 6 复验记录”）。
- 保护目录自 baseline_revision=2 后本引擎仍未写入 SKILL_ROOT / P5_DIR（只读 import + `sys.dont_write_bytecode=True`）；
  `scratch/pytest_full_summary.json` 已更新为 163 passed / 1002.71s / returncode 0；外部并发新增仍以
  `scratch/external_p5_delta.json` 的已登记名单核验。

## Phase 6 复验记录（2026-12-27 17:10:59，提交 `09019f3`）

- `scripts/verify/phase6_check.py` → **pass=true, exit 0, 29/29 checks true**（`scratch/p1_phase6.json`）。
  关键项：baseline 125/125 文件 sha256 + mtime_ns 全匹配；skill_scripts_py 23/23、skill/p5 的 `__pycache__` 文件 0 个；
  no_gui_imports hits=[]；protected_path_literals 仅出现在 allowlist（README.md、configs/default.yaml、
  scripts/verify/phase0_check.py、tests/test_batch_approval.py、tests/test_cli.py、tests/test_pipeline_pixels.py）；
  schema_snapshot_matches_runtime（3/3 keys）；git status clean、HEAD=09019f3（main）；
  production runtime 无 daemon.json、无残留 engine 进程/端口；full_pytest_passed（163 passed、0 failed、0 errors、
  1002.71s）且与 `pytest --collect-only -q` 的 163 一致；decisions_has_phase6_record=true。
- **外部并发新增（第二次）**：15:53–15:54 外部 P6 全尺寸交付工作在 P5_DIR 新建
  `_正式P6全尺寸驱动.py`（6773 B，sha256 d7e1bf9c…e20a836，mtime 15:53:07）与
  `_核验并交付P6成片.py`（16559 B，sha256 ceefcf19…eb6d197，mtime 15:54:32）；17:09 仍见外部 python 进程
  PID 63216（父 56184）与 PID 63148（父 63216，16:48:07 启动）在跑
  `_正式P6全尺寸驱动.py finalize --job …\修图任务\…`。非本引擎工作；只登记名字/元数据，不读内容。
  已追加进 `scratch/external_p5_delta.json`（该 scratch 文件被 .gitignore 忽略，仅本机证据）。
  因此第一次 phase6 运行 2 项失败（no_unexpected_new_group_files、p5_top_py_unchanged_or_documented_external：
  95 baseline + 5 已登记 + 2 新增 = 102），登记后重跑 29/29 true；
  baseline 125 文件本身未变（95 个 P5 top-level py 全部 sha/mtime 匹配）。

## D-022（2026-12-27 17:50）评审清单二次收口：P0 证据补齐、P1-3 跟踪基线 + junit、P1-4 MCP、P2 文档

> **范围**：按 16:08:41 的评审清单逐项收口。D-020/D-021 只完成了 P0-1 实现与 P0-2 的默认余量/残色指标
> 的一部分；本条补齐剩下的证据、基线/junit 收口、MCP 版本协商与 text 完整性、报告与脱敏文档。
> **本条数字为最终状态**；D-021 的 `163 passed / 1002.71s` 与 D-020 的 `E2E elapsed 372.5s`
> 是中间状态，被本条与重生成的 `docs/E2E_REPORT.json` 取代。

### P0-1 全尺寸导出：补 2400×1600、Orientation=6 的硬测试

- D-020 的导出实现（`prepare_export_working` / `OUTPUT_SIZE_POLICY="upright_original"` / `export_max_side` /
  `_is_reusable` 绑定 policy + cap）未变；新增两个测试（`tests/test_export_resolution.py`）：
  - `test_export_2400x1600_orientation6_default_is_upright_original`：合成 2400×1600 横向图、JPEG 以
    Orientation=6 存储为 1600×2400；`project.open(max_working_side=800)` 得 `original_dimensions=[2400,1600]`、
    `working_dimensions=[800,533]`；默认 `export.image` 得 `width/height=2400/1600`、
    `original_dimensions == output_dimensions == [2400,1600]`、`full_resolution=true`、`export_max_side=null`、
    `output_size_policy="upright_original"`、输出 EXIF Orientation=1、`exif_dims_ok=true`、`orientation_ok=true`、
    `verify_metadata_only → ok=true`、源文件 sha 未变。
  - `test_batch_2400x1600_orientation6_fullres_and_resume_invalidated_by_size_policy`：`batch.propose`
    `max_working_side=800, preview_max_side=640`（1 图、2 方案）→ deliver → approve → 默认 finalize（resume=true）：
    `full_resolution=true`、每张 `original_dimensions=output_dimensions=[2400,1600]`、`reused=false`、Orientation=1、
    metadata 复核 ok；**紧随其后** `batch.finalize(resume=true, export_max_side=1600)`：`reused=false`、
    `status="ok"`、`output_dimensions=[1600,1067]`、`full_resolution=false`、`export_max_side=1600`、
    新 `file_sha256 != 旧值`、PIL size=(1600,1067)、源文件 sha 未变。→ 改输出尺寸参数命中 cache key，
    不会复用旧全尺寸文件（provenance 中 `output_size_policy` + `export_max_side` 都绑定）。
- `pytest --collect-only -q`：**169 tests**（原 163 + 2 个 2400×1600 导出测试 + 2 个 MCP 测试 + 2 个配置可覆盖测试）。

### P0-2 蒙版叠加图可读性 + E2E Part A 边界环带与 4× 角图

- `pipeline/masks.py::make_mask_overlay`：保留蒙版内 50% 红色半透明填充，同时把旧 1px 内缘改为**内边界闭合亮青描边**：
  短边 <400 用 2px、否则 3px（`distanceTransform(inside) <= outline_px`）；rim 颜色
  `[0.05,1.0,0.95]` 以 88% 覆盖（`orig*0.12 + cyan*0.88`）；`outside = ~inside` 逐像素原样拷回仍 bit-equal。
  `tests/test_snow_and_cleanup.py::test_prepare_masks_overlay_only_inside_mask` 加断言：`outline_px in (2,3)`、
  rim 像素数 >500、rim 平均 `G−R>0.30` 与 `B−R>0.25`、rim == 预期青色配比（8-bit 量化容差内）、
  outside bit-equal、非 rim 的内部仍为半透明红填充。
- `scripts/verify/phase5_e2e.py`（`docs/E2E_REPORT.json` 由脚本真实重生成，**未手拷字段**）：
  - Part A 的 `boxes_norm` 用 `synth_fixtures.passerby_boxes_norm()` 的**紧贴纯红核心框**（不手留边距），
    `object.prepare_masks` 只传默认参数（不传 expand_ratio/dilate_px）。
  - 新 `_red_ring_metrics`：以最终 mask PNG 为界，`band_px=max(12,min(24,round(0.012*max(H,W))))`（本次 13）；
    内环 `mask>0 && dist_in<=band`、外环 `mask==0 && dist_out<=band`；`redness=R-max(G,B)`（0–255）。
  - 断言：清理前内环 p95 ≥150；清理后内环 p95 ≤15、max ≤30、`inner−outer p95 ≤3`、`redness>80 的像素数=0`；
    并在最终导出上重复同一检查。
  - 新 `_write_corner_zoom`：蒙版 bbox 四角各取 72×72 源像素（外侧 14px 语境）以 **4× NEAREST** 放大，
    左右并排「清理前（左）/清理后（右）」，输出 `e2e_outputs/part_a/inspection/清理边角放大对比_4x.png`
    （PNG，sha256 `94a93d8a…2f02878`，32085 B；四角 crop_xywh：左上 [856,568,72,72]、右上 [952,568,72,72]、
    左下 [856,780,72,72]、右下 [952,780,72,72]）。
  - E2E 顶部新增字段 `"visual_inspection": "SKIPPED_NO_VISION_MODEL — 已完成客观像素/质量门断言，需外部视觉模型目检"`；
    `preview_files_to_inspect` 17→25 项：全部 10 张 proposal-previews、方案总览、4 张面部统一细节对比（img_0001/0003/0004/0005）、
    mask_overlay、retouch detail、cleanup comparison、cleanup corner 4×、Part A 导出、5 张最终成片。
  - **重跑结果：`pass=true`，exit 0，`elapsed_seconds=311.2`（17:41:42 启动，17:46:57 完成）**。
    - Part A（15 步 CLI）：export_policy 仍为 `upright_original`、`full_resolution=true`、`export_max_side=null`、
      `original_dimensions=output_dimensions=[1100,1000]`、`pipeline_version="photo-engine-pipeline-v2"`、
      `working_source="override"`；P5 jac_min=0.794 / jac_max=1.4194 / achieve_ratio=0.9856；`source_sha_unchanged=true`；
      `mask_margin = {expand_ratio:0.08, dilate_px:0, mask_pixels:35840, warnings:[]}`；cleanup `changed_pixels=35785`、
      `outside_mask_unchanged=true`；`boundary_residue = {level:"ok", suspected:false, band_px:7, max_redness_excess_p95:-1.0, warnings:[]}`。
    - **环带红度（0–255）实测**：清理前 inner p95=255.0 / max=255.0、outer p95=10.0、`redness>80` 像素 26400；
      清理后 inner p95=**9.0** / max=**10.0**、outer p95=10.0、inner−outer p95=**−1.0**、`redness>80` 像素 **0**；
      最终导出（全尺寸、经 retouch/color/snow）inner p95=16.0 / max=18.0、outer p95=18.0、inner−outer=−2.0、`>80` 像素 0。
    - Part B（MCP stdio，5 图 2 方案）：proposal `seconds=72.47`、distinctness `mean=4.22513 / min=4.15442`（pass）；
      finalize `counts={total:5, completed:5, reused:0, rendered:5, errors:0}`、`snow_summary.pass=true`（outdoor 3/3 enabled、
      indoor 2/2 skipped）、每张 `original_dimensions==output_dimensions`（img_0002 900×600，其余 1100×1000）、
      `metadata_ok=true`、`quality_gate_pass=true`；`finalize.export_policy={output_size_policy:"upright_original",
      full_resolution:true, export_max_side:null}`。
  - 新增的清理对比产物：`cleanup_comparison`（`compare_76917d8d983c.jpg`）与 `cleanup_preview`（`preview_76917d8d983c.jpg`），
    蒙版叠加图 `mask_overlay_c_3c65d326.png`（这些绝对路径见最终交付回复与 E2E 报告 `part_a.artifacts`）。

### P1-3 收口：git 跟踪基线、删除 scratch 白名单、junitxml 证据

- 新 **`docs/integrity_baseline.json`**（73,898 B，git 跟踪）：
  - `revisions["1"]`：Phase 0 原始快照 **124** 文件（04:30Z = 05:30:02Z 创建；SKILL_ROOT：SKILL.md + references + 23 个 scripts .py
    + 0 pyc；P5_DIR 顶层 94 个 .py + 0 pyc；每文件 sha256 + mtime_ns）。
  - `revisions["2"]`：rev2 **125** 文件（+1 个 P5 顶层 .py），含 `rebaseline_reason`；每文件 sha256 + mtime_ns。
  - `user_acknowledged_external_delta`：把 rev1→rev2 的差异**单独**双记录：修改 `_粉润加量_离线预检.py`
    （rev1 sha `9d5d70c3…a9ec7` / mtime 1798349300544273600 → rev2 sha `5167cada…af1` / mtime 1798349464398062700）；
    新增 `_正式粉润加量P5驱动.py`（rev1=null → rev2 sha `0a12d336…99ce4` / mtime 1798349725215958000）。
    不把 rev2 冒充最初基线。`provenance` 记录从 `scratch/baseline_integrity*.json` 迁入的来源。
- 重写 **`scripts/verify/phase6_check.py`**（34 checks）：只读该 tracked 文件，不再读 `scratch/baseline_integrity.json`
  或 `scratch/external_p5_delta.json`，**删除“补白名单凑 pass”机制**。
  - 硬门禁：`baseline_file_is_git_tracked`；`baseline_contains_rev1_124_rev2_125`；`baseline_acknowledged_delta_matches_revisions`
    （rev1→rev2 的 added/modified 必须精确等于 acknowledged，双 digest 对应）；rev2 的 125 文件全部存在、
    `sha256` 与 `mtime_ns` 全匹配（`baseline_files_fully_matched`）；`skill_root_fileset_exactly_equal_baseline`
    （SKILL.md、references、scripts/*.py、scripts/__pycache__/*.pyc 当前集合必须与基线完全相同）；
    `skill_pycache_unchanged` / `p5_pycache_unchanged`（无新增 pyc）；`p5_baseline_top_py_all_present`。
  - **informational only**：`external_new_p5_py` = 当前 P5_DIR 顶层相对基线新增的 .py 名单（动态，本次 7 个：
    `_P6方案构建.py`、`_核验并交付P6成片.py`、`_正式P6全尺寸驱动.py`、`_正式P6驱动.py`、`_生成P5对比P6轮廓看板.py`、`安装器P6.py`、
    `轮廓曲线引擎V6.py`）；**不进入 checks，不影响 pass/fail**，也不要求任何外部临时文件继续存在或必须消失。
  - 保留：`no_gui_imports`、`protected_path_literals_only_in_allowlist`（6 文件白名单：
    `configs/default.yaml`、`README.md`、`scripts/verify/phase0_check.py`、`tests/test_batch_approval.py`、`tests/test_cli.py`、
    `tests/test_pipeline_pixels.py`；新 tracked 的 `docs/integrity_baseline.json` / `configs/local.example.yaml` 经扫描不在其中）、
    `schema_snapshot_matches_runtime`、`git_status_clean`、`git_history_has_phase_commits`、`git_branch_main_and_head`、
    `license_mit`、`production_runtime_no_daemon_json`、`no_leftover_engine_processes`、`no_engine_listening_ports`、
    `pytest_collection_count_at_least_125`、`decisions_has_phase6_record`。
  - **pytest 证据只读 pytest 原生 `--junitxml`**：`junit_evidence_file_exists` / `junit_evidence_parseable` /
    `full_pytest_passed`（tests/failures/errors/skipped 计数，0 failure/0 error）/ `junit_tests_count_matches_collection` /
    `junit_testcase_elements_match_tests_attr` / `junit_head_sidecar_valid` / `junit_head_matches_git_head`
    （sidecar HEAD 必须 == 当前 `git rev-parse HEAD`）。不再读手写 `scratch/pytest_full_summary.json`。
- 新 **`scripts/verify/run_full_pytest.py`**：调用 `python -X utf8 -m pytest tests -v --tb=short --junitxml=scratch/pytest_junit.xml`
  （设 `PYTHONPATH=src`, `PHOTO_CPU=1`, `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUTF8=1`）；跑前/跑后各取 git HEAD，
  一致才写 `scratch/pytest_junit.head.json`（`head`, `junit_xml`, `command`, `returncode`, 起止时间）；HEAD 跑动则 exit 3 不写 sidecar。
  本机只保留 gitignored 的原生 junit 与本脚本 sidecar 作为运行证据，硬门禁的基线来源是 git 跟踪的 `docs/integrity_baseline.json`。
- 预演（未提交前）`phase6_check.py`：34 checks 中 `baseline_files_*`/`skill_*`/`p5_*` 全 true，`external_new_p5_py` 7 个；
  仅预期中的 6 项 false（未 tracked、git 未 clean、无 junit、junit HEAD 不匹配等）。
- **提交前 `phase0_check.py`（未改动，rev1 严格断言）**：exit 1，`pass=false`，19 项里仅 2 项 false：
  `protected_sources_unchanged`（`file_count=125`，相对 rev1 多出 7 个外部 `new_file`，没有 modified；
  它们是 `_P6方案构建.py`、`_核验并交付P6成片.py`、`_正式P6全尺寸驱动.py`、`_正式P6驱动.py`、`_生成P5对比P6轮廓看板.py`、`安装器P6.py`、`轮廓曲线引擎V6.py`）
  与 `p5_top_level_py_all_recorded`（`top_py_count=102`，missing = 同样 7 个）。其余 17 项 true，无 `no_new_pycache` 失败。
  这是外部并发会话继续写 P5_DIR 的事实，**不是本引擎写入**；本引擎全程只读 SKILL_ROOT/P5_DIR（`sys.dont_write_bytecode=True`）。

### P1-4 MCP：版本协商与 legacy text 完整性

- `mcp_stdio.py`：`SUPPORTED_PROTOCOL_VERSIONS=("2024-11-05","2025-03-26")`、`DEFAULT_PROTOCOL_VERSION="2024-11-05"`。
  `initialize` 仅在客户端 `protocolVersion` **属于集合**时回显，否则（`2025-11-25`/`1999-01-01`/空串/非 str）回默认 `2024-11-05`。
- `content_text(envelope)` > `CONTENT_TEXT_LIMIT=24000`：text 用不丢结论的压缩：
  保留 `ok`, `command`, `engine_version`, `state`（含 token）, `error`, `warnings`, `clamped`, `artifacts`，`data` 带界摘要；
  `metrics` → `{booleans: {点分路径→bool}, 各 gate/quality/cleanup_report/retouch/snow_report/exif_report/boundary_residue/pipeline 的带界摘要,
  _note}`（收集最多 600 个布尔、列表看前 4 项），附 `metrics_truncated=true`；
  `full_report_path` 指向持久化的**完整信封** JSON：项目 `projects/<project_id>/previews/mcp_full_envelope_<sha12>.json`，
  批量调用 `batch_dir/proposal-previews/mcp_full_envelope_<sha12>.json`，兜底 `runtime/mcp_full_reports/`（原子写）。
  `structuredContent` 始终是完整信封。
- 新增 `tests/test_mcp_stdio.py::test_protocol_version_unsupported_falls_back_to_default` 与
  `::test_large_envelope_legacy_protocol_text_keeps_all_decision_fields_and_full_report_path`（用真实 dispatch 构造 >24000
  字符信封：断言 text 含全部 gate/pass 布尔、snow_report/exif_report 摘要、`full_report_path` 存在且读回 JSON == `structuredContent`）。
- 文档：`docs/PROTOCOL.md` §6（集合协商、text 精简与 full_report_path、HTTP 两步非原子、超时）；`SKILL.md` §2.1/2.2 与 §6
  写明正式修图**优先 `--mode local`**（`object_apply_cleanup` 原子），`--mode http` 是两步非原子、多客户端并发有
  状态竞争风险；`batch_propose` 实测约 **72–95 秒**，提醒外部 MCP 客户端 `tools/call` 超时设 **≥300 秒**（勿用默认 60s）。

### P2 文档 / 可覆盖配置 / 脱敏待办

- 新 `tests/test_config_override.py`（2 tests）：`load_config()` 在默认 YAML 之上支持
  `configs/local.yaml`（gitignored，`configs/local.example.yaml` 为占位示例）与 `PHOTO_ENGINE_LOCAL_CONFIG`
  深度合并；`PHOTO_ENGINE_PROTECTED_DIRECTORIES`（JSON 数组）覆盖保护目录并仍然 `protected_path` 拒绝；
  不修改 `configs/default.yaml` 默认值（本机默认照样可跑）。`.gitignore` 加 `configs/local.yaml`。
- `README.md`：tests 数 169、环境变量表（`PHOTO_ENGINE_LOCAL_CONFIG` / `PHOTO_ENGINE_PROTECTED_DIRECTORIES`）、
  Phase 6 证据说明改为 tracked baseline + `run_full_pytest.py` junit 流程、新增整节「**开源 / push 前隐私脱敏待办**」
  （列出 `configs/default.yaml` / README / DECISIONS / integrity_baseline.json 中的本机路径
  — 以及 push 前改为 env/local override/占位符、确认 ignored、重跑测试的步骤；本轮只做仓库内配置可覆盖性支持，
  **不改 default YAML、不建 GitHub 远端、不 push**）。
- 本次新增的 source/config 代码只有 `config.py` 的覆盖逻辑与 `mcp_stdio.py` 的兼容性修复、`masks.py` 的 overlay 描边；
  其余为测试/脚本/文档。

### 交付前代理自身的图像抽检（不是自动 E2E 的视觉判定）

E2E 脚本生成的 `visual_inspection` 字段保持评审要求的固定值
`SKIPPED_NO_VISION_MODEL — 已完成客观像素/质量门断言，需外部视觉模型目检`（自动 E2E 不含视觉主观判定）。
写汇报前，代理用 `read_image` 实际打开并查看了以下产物（不是逐张全量美学验收）：

- `e2e_outputs/part_b/batch/方案总览.jpg`：5 组代表图，img_0001/0002 标注 indoor 跳过雪花，
  img_0003/0004/0005 标注 outdoor 已加雪；A（净白微粉）偏冷白、B（元气粉白）偏暖粉；缩略图尺度下
  五官与构图未见明显扭曲。
- `mask_overlay_c_3c65d326.png`：红块的一半透明红填充外有连续亮青色细轮廓，轮廓可辨且在红块上，
  未覆盖人脸或手。
- `清理边角放大对比_4x.png`：四角左侧 before 为纯红块、右侧 after 为米灰背景，未见肉眼可辨的红边/鬼影；
  每角标签可读（最顶部总标题右端略被裁切，四角各自的两行标签与图仍完整可读——记作后续可改善的排版小瑕疵）。
- `compare_76917d8d983c.jpg`：原图 vs 清理预览，右侧红块已替换成背景，整图尺度下未见明显接缝。
- `面部统一细节对比-img_0001.jpg`：原图 / A / B 并排，A 较冷白、B 较暖粉，五官无明显扭曲；
  `part_b/batch/final/out01.jpg`：雪点可见、人像与颜色正常。

未逐张看的产物包括其余 4 张 final、其余 3 张面部对比、10 张 proposal-previews 等，仍需按
`E2E_REPORT.json.preview_files_to_inspect`（25 项）由用户/外部视觉模型确认最终肤色美感与雪效。

### 最终收口（提交前后全量回归、提交与 Phase 6）

- **提交前（同一份最终代码，HEAD=`6eec75490cb8a8558f0bf474aab56569ec704759`）**：用
  `scripts\verify\run_full_pytest.py` 跑全量 pytest 并由 pytest 原生 `--junitxml=scratch\pytest_junit.xml` 产出证据。
  原始结尾统计行：`================ 169 passed, 10 warnings in 842.66s (0:14:02) ================`（exit 0）。
  JUnit XML：`tests=169, failures=0, errors=0, skipped=0, time=842.649`；同目录 `pytest_junit.head.json` 记录
  `head=6eec75490cb8a8558f0bf474aab56569ec704759`（与当时 `git rev-parse HEAD` 一致）。
  - `phase1_check.py` exit 0 pass=true（8/8；内嵌 53 passed in 15.97s）
  - `phase2_check.py` exit 0 pass=true（9/9；真实 LaMa→P5→调色→室外雪→全尺寸导出；elapsed 86.13s）
  - `phase2b_check.py` exit 0 pass=true（110.25s；4 张全尺寸、resume、摘要绑定、雪花审计）
  - `phase3_check.py` exit 0 pass=true（动态端口 6196；401 鉴权、CLI over HTTP、graceful stop、daemon.json 删除）
  - `phase4_check.py` exit 0 pass=true（10 行 MCP stdio、18 工具、EOF 0.229s 秒退、真实像素调用）
  - `phase5_e2e.py` exit 0 pass=true（见上，elapsed 311.2s）
  - **`phase0_check.py` exit 1 pass=false（如实保留，不是本引擎的失败）**：19 项中 17 项 true；仅
    `protected_sources_unchanged` 与 `p5_top_level_py_all_recorded` false。diffs 全是 `kind="new_file"` 的 7 个外部
    P5 顶层 `.py`（`_P6方案构建.py`、`_核验并交付P6成片.py`、`_正式P6全尺寸驱动.py`、`_正式P6驱动.py`、
    `_生成P5对比P6轮廓看板.py`、`安装器P6.py`、`轮廓曲线引擎V6.py`），0 个 modified/missing；`top_py_count=102`。
    这是外部 P6 会话在我们运行期间继续写 P5_DIR 的事实；本引擎从未写 SKILL_ROOT/P5_DIR，也未改 `phase0_check.py` 的
    rev1 严格断言。原始失败详情存于 gitignored `scratch/p2_phase0_precommit.json`（本地证据）。
- **提交与提交后复跑**：本轮所有修改打成一个提交（见最终交付回复的 HEAD）；随后**不改任何跟踪文件**，在同一干净 HEAD
  再跑一次 `run_full_pytest.py`（junit + 新 HEAD sidecar），再跑 `phase6_check.py`。提交后的真实统计行、HEAD 与
  phase6 退出码只写在本会话的最终交付回复中，避免“再补一条文档 commit 导致 junit 记录的 HEAD 过期”的循环。

## D-023（2026-12-27 20:33）外部复核收口：保护目录硬底线并集、Phase 6 容错、如实记录

### 外部复核结论（第二轮：P0-1 / P0-2 / P1-3 / P1-4 已独立核实）

- 外审独立重算：tracked 基线 125 文件 sha256 + mtime_ns 全等、SKILL_ROOT 30 文件集合相等、0 pyc；独立跑通 17 项关键
  测试与 MCP 协议测试；E2E 报告 blob 一致、`src/` 自 17:38 后无改动、最终干净 HEAD 全量 169 passed 的时间线合规。
- **新 P0 安全回归（本轮必修）**：`PHOTO_ENGINE_PROTECTED_DIRECTORIES='[]'` 后，MCP stdio `project_open` 对受保护目录下
  的不存在探针不再返回 `protected_path`，而被当成普通不存在文件返回 `validation_error`。根因：`config.py` 的
  `_deep_merge` 与 env 对 `protected_directories` 列表直接替换，`paths.get_protected_directories()` 只读合并后的那一个
  列表；而 `configs/local.yaml` 是 gitignored 且会被静默加载。修复范围不含任何调色预设。
- **`phase6_check.py` 稳定性（本轮必修）**：外部审核连续 3 次 exit 1。前 31 项 checks 全 true，随后
  `Path(meta.get("junit_xml", "")).resolve() == junit_path.resolve()` 在本机 NTFS 上稳定抛
  `OSError: [WinError 0] 操作成功完成。`（ctypes `GetFinalPathNameByHandleW` 返回 len=0/err=0），导致 `main()` 兜底只输出
  `phase/pass/error/checks` 四个键，`junit_head_sidecar_valid`、`junit_head_matches_git_head`、`decisions_has_phase6_record`
  三项未执行。不是靠重跑换 inode 规避，而是逻辑上不再依赖 `Path.resolve()`。

### 任务 A 修复（保护目录黑名单：只增不减的硬底线）

- `src/photo_engine/config.py`：`load_config()` 先记下 `default.yaml` 的 `protected_directories` /
  `extra_protected_directories`；合并 local YAML 后再次取 local 的追加项；env `PHOTO_ENGINE_PROTECTED_DIRECTORIES`
  JSON 解析失败或遇到非字符串项只忽略该项/该值，**默认项不受影响**。最终
  `engine.security.protected_directories = 去重保序(default + local protected + env + default extra + local extra
  + 合并后 protected/extra)`；`[]`、`["Z:/fake"]`、`"[]"` 或只含假目录的 local 都不能削掉默认项。
- `src/photo_engine/paths.py`：`_norm()` 统一 `normcase(normpath(abspath))`；新增 `_resolve_or_abs()` 包
  `Path.resolve()` 的 `OSError/RuntimeError` 回退为规范化绝对字符串路径；`assert_path_not_protected` 对目标解析同样
  fail-closed（解析失败不能跳过保护检查）。`get_protected_directories(cfg=None)` 自身直读 `configs/default.yaml`
  并把 `(default protected + default engine pgr_scripts_dir) ∪ cfg 的 protected/extra ∪ 当前生效 pgr_scripts_dir`
  做规范化去重并集——即使调用方直接传 `{"engine":{"security":{"protected_directories":[]}}}` 也保留全部 6 个默认目录；
  生效的 `pgr_scripts_dir` 本身也在保护范围内。
- 配置示例与 README 同步：`configs/local.example.yaml` 改成明确的追加示例（不再诱导替换默认名单）；
  README 环境变量表 / 保护红线 / 隐私脱敏待办写明“默认名单永远生效，local.yaml 与 env 只能追加”以及未来开源
  脱敏前必须先把本机保护目录迁移到 local 追加项并验证保护有效。**`configs/default.yaml` 的 6 个默认
  protected_directories 本轮原样未动。**
- 重写 `tests/test_config_override.py`（11 passed in 1.50s）：默认 6 项完整；local 深度合并 + 追加；
  env `[]` / `["Z:/only_fake_dir"]`；local 空列表 / 假目录列表；`extra_protected_directories`；直接传 dict cfg；
  自定义生效 `pgr_scripts_dir`；非法/畸形 env 项；`Path.resolve` 抛 `OSError(22)` 时仍 `protected_path`。

### 任务 B 修复（phase6_check 不因单项异常崩溃、完整 schema、可重复通过）

- `scripts/verify/phase6_check.py`（重写）：不再调用 `Path.resolve()`；新增纯词法 `_norm_path()`（fspath → 字符串 →
  normcase/normpath/abspath，`OSError` 时纯字符串回退）；sidecar 路径比较改为 `_norm_path(meta["junit_xml"]) ==
  _norm_path(junit_path)`，WinError 0 下仍能正常给出 True/False。每个检查走 `_check(name, func)` 独立
  try/except，异常记 `{"pass": False, "error": repr(exc)}` 并继续；`run()` 开头 `CHECKS.clear()`；
  `_finalize_checks()` 补齐任何未执行的 `EXPECTED_CHECKS` 为 `check_not_executed`；`_result()` 顶层键集合固定为
  `RESULT_KEYS`（含 `phase, pass, generated_at, git, baseline, external_new_p5_py, pytest_junit, checks,
  failed_checks, summary, error` 等 14 个）；`main()` 最外层 `except Exception` 也走同一 `_result()` 完整 schema，
  stderr 才写 traceback，stdout 严格单行 JSON，退出码 1；用 `--junit-xml` 指向坏文件时可得到正常 `pass:false` 与
  非空 `failed_checks`。
- 新增两项保护底线硬检查（`EXPECTED_CHECKS` 从 34 → **36**，`len(checks)` 即 36）：
  `protected_directories_include_defaults`（默认 6 项 + pgr_scripts_dir 在 `get_protected_directories()` 中）；
  `protected_directories_cannot_be_cleared_by_env`（子进程设 env `[]` 与 `["Z:/only_fake_dir"]`，每个默认/protected
  目录下纯路径不存在 probe 及假目录 probe 均 `code=="protected_path"`；直接 dict `protected_directories:[]` 传给
  `get_protected_directories(cfg)` 也不丢默认项）。D-022 里的 34 是上轮记录，本轮为 36；README 不写死易腐数字。
- `scripts/verify/run_full_pytest.py`：junit / sidecar / repo 路径改为词法绝对路径，不调用 `resolve()`；pytest 命令加
  `-p no:cacheprovider`；sidecar 的 `head` 仍要求与当前 `git rev-parse HEAD` 一致。
- 新增 `tests/test_phase6_robustness.py`（5 passed in 12.42s）：monkeypatch `Path.resolve` 抛 `OSError(22)` 时全套 36 项
  checks 仍完成后 3 项（`junit_head_sidecar_valid` / `junit_head_matches_git_head` / `decisions_has_phase6_record`）正常
  算出且结果键与 `RESULT_KEYS` 完全相同；`_collect_count` 抛异常时后续检查继续、对应项 error 记录；
  `_check` 单测；`main()` 最外层兜底输出单行 JSON 完整 schema、失败键非空、traceback 只在 stderr；`_norm_path` 不触发
  resolve。
- **提交与最终回归（如实记录）**：本轮提交的最终 HEAD 见最终交付回复；提交后干净 HEAD 的
  `run_full_pytest.py` 通过（pytest 原生 junitxml + HEAD sidecar），`phase6_check.py` **连续 3 次** exit 0 / pass true
  / 36 checks / failed_checks `[]`；负向演练（临时副本 junit tests 数改错、不可 resolve 副本路径）分别得到
  pass=false + 对应 failed key 与不崩溃的完整输出，演练后现场恢复、git 仍干净。MCP stdio 实测：正常 env 与
  `PHOTO_ENGINE_PROTECTED_DIRECTORIES='[]'` 下，6 个默认保护目录的 nonexistent probe 与 `pgr_scripts_dir` 下 probe
  都返回 `protected_path`。**精确数字以本轮最终交付回复为准，不在本文件伪造。**

### 任务 C 如实记录（外部视觉复核与已知瑕疵，本轮不改功能）

- 外部带视觉模型的独立复核结论：**方案 A（`porcelain_rosy`，净白微粉）冷白自然**；**方案 B（`vital_cream_rosy`，
  “元气粉白”）实际观感偏暖黄/橘，而不是“粉白”**。本轮**不改**任何调色预设（`porcelain_rosy` /
  `vital_cream_rosy` 参数原样保留），把这作为用户知情提示：正式副本试跑选 B 时不要被“粉白”名字误导；最终按用户
  自己看预览后的选择走严格审批。D-022 中代理先前对 B “偏暖粉”的描述被本次外部视觉复核更新为“偏暖黄/橘”。
- 已知非阻塞显示瑕疵：`e2e_outputs/part_a/inspection/清理边角放大对比_4x.png` 顶部总标题末尾“素”字因画布宽度
  622px 不足被裁（完整文字需要约 639px）。四角各自的 before/after 标签与画面完整可读。本轮**不改 E2E 绘图脚本、
  不重跑 E2E**，仅挂账。
- D-022 的“169 passed / 34 checks”是上一轮历史记录；本轮因新增测试与检查项，测试总数与检查数由
  `pytest --collect-only` 与 `phase6_check.py` 输出为准（检查项为 36）。此前已如实说明：Skill 仍未安装、
  未 push、未触碰正式照片与外部源码目录（125 文件 sha/mtime 全等），也不声称具备正式原片放行资格。

## D-024（2026-12-28）审核收口：P6S 原生修容、RAW 全尺寸、启动解耦与 metadata_source_path

依据：`<REVIEW_DOC_1>` 与
`DSH修复参考包_P6S轮廓与参数`（`contour_beauty_smoke.py` v19 定稿 / `_官方轮廓修容统一驱动.py` / `verified_profiles_and_params.json`）。

### P0 原生 Bug 修复

- **RAW 尺寸**：`pipeline/decode.py` 的 `upright_dimensions()` 对 RAW 返回 None（不再把 NEF IFD0 160×120 缩略图当原图）；
  `decode_to_working_png(raw, ..., None)` 不再硬编码 6000；新增 `pipeline/raw_decode.py`，直接读配置的 darktable-cli，
  按 5.8 语法把 `--width/--height` 放在 `--core` 之前（`--disable-opencl`、`--conf` 在其后）。RAW 始终先全尺寸解码得原像素，
  需要小工作图时才在内存中降采样。`EXPORT_WORKING_VERSION = upright-original-v2`。
  `prepare_export_working()` 的 original/output 都取实际 darktable 开发像素（NEF 7588 5600×3728；7745 转正 3728×5600；
  CR3 7873 6984×4660；7837 转正 4660×6984），不会再因缩略图“拒绝放大”拦截，也不缩到 6000。
- **FNumber 与不删已完成候选**：`exporter._same_tag()` 对 FNumber 用 `round(src,1)==round(dst,1) 且 abs(diff)<=0.051`
  （1.68179283050743 vs 1.7 通过；1.7 vs 1.8 拒绝）；其余 EXIF 数值比对仍严格。`retain_failed_verify()` 把二次核验失败的
  渲染候选移到 `<out_dir>/_failed_verify/`，写 `<name>.exif_report.json`（含完整 exif_report、exif_sample、候选路径），
  `EngineError.details` 给 `candidate_path` / `exif_report_path` / `exif_report`；单张导出与 `batch/approvals.finalize`
  都不再在 finally 删除已渲染候选；StageCache 保留。
- **color.grade 试算文件不覆盖**：`render_project(..., trial_key=...)` 的 artifact digest 纳入 `state_token`、完整
  `color_override` 规范哈希与 `trial_key`（preset_id / grade / grade_delta / regions / regions_delta / mode / strength /
  planned grade）。同一 token 下两次不同试算的 preview/comparison/detail 路径互不相同、旧文件不覆盖。
- **original_dimensions**：新项目写入真实 upright 原始像素（RAW 取全尺寸解码尺寸）；`project.open` 返回值带该字段与
  `metadata_source_path`；旧 state.json 为 null 时在 `ProjectStore._load_dir` 只读探测 source（RAW 用临时目录全尺寸
  darktable header；非 RAW 用 PIL）补齐并回写，warning `original_dimensions_backfilled_from_source`。
- **轮廓预设注册表**：`src/photo_engine/retouch/registry.py` 内置 4 套 P6S profile，`engine.contour.profiles` 可按配置扩展；
  `schema.get().contour = {default_preset: P6S_正脸柔塑B, whitelist: 已注册 4 名, registry: native_p6s, legacy_aliases}`。
  `P5_自然曲线精修` 仅作别名映射到 `P6S_正脸柔塑B`，不执行旧 P5 wrapper/暗影沟逻辑。`configs/default.yaml` 的 contour
  section 改为 `profiles: {}`（不再依赖 `preset_whitelist`/`allow_experimental_presets`）；`presets.py` 的默认 contour 同步 P6S。
- **启动解耦**：`bootstrap.ensure_bootstrap()` 只要求 `pgr_scripts_dir/photo_workflow.py`，不要求 P5 文件、不向 sys.path
  注入 P5_DIR（只有旧 `ensure_p5_installed()` 显式调用时才插入）。`external_modules()` 仅 eager import 核心六模块；
  `snow_engine`、`lama_engine`、`photo_workflow`、`design_workflow` 与旧 P5 wrapper 改为 `_ExternalNamespace.__getattr__`
  懒加载。`runtime_ext.ensure_ready()` 默认 `install_p5=False`；`assert_external_ready()` 只检查核心链。旧的
  `snow.apply` / `project.set_scene` / cleanup 命令和 `render_project` 对历史 snow/cleanup op 的读取渲染都保留。

### P1 原生 P6S 收编（1:1 移植参考算法）

- 新包 `src/photo_engine/retouch/`：`contour_beauty.py` 从 `contour_beauty_smoke.py` v19 移植（`_extract_jaw_outline` /
  `_sculpt_face_one` / `apply_face_curve_beauty` / `apply_body_curve_smoothing`）；删掉外部 V5/V6 依赖，内化
  `_resample_arclength` 与 `_build_feature_mask`（`ppe.LEFT_EYE/RIGHT_EYE/LEFT_BROW/RIGHT_BROW/LIPS/NOSE_ALA` + 瞳孔圆，
  不含下颌）。保留语义 FACE_NECK 轮廓、241 节点弧长、位置空间凸组合 Q、双尺度弧长高斯反射边界、NW 凸组合位移场、
  五官硬零/旁人/ROI 保护、全局统一 α 16 步二分（det 0.78–1.45）、下巴尖 ≤0.6% 面宽；未使用 V6 `_unit_normals`、
  未使用 TPS/法线轨道/最近线段投影/tanh/clip 位移/局部空间 mask。
- 性能：NW 场在 ROI ≥480px 用 1/2、≥1024px 用 1/4 网格（中心对齐）计算后双三次上采样，全分辨率梯度/det/α 二分
  保持精确（`_sculpt_face_one` 注释）；修了参考里 act<=16 时 jmin 未绑定的边界（默认 1.0）。
- `pipeline/retouch.py` 完全改写：一个 retouch 槽位固定 `skin`（`ppe.retouch_professional`）→ `contour` →
  `body_contour`；`RETOUCH_STAGE_VERSION = p6s-native-retouch-v1`，cache key 含 profile 与完整 params/strength。
  `RETOUCH_FLOAT_RANGES` 加 `contour_amount`、`body_amount` (0–1)，`RETOUCH_BOOL_KEYS` 加 `contour_enable`/`body_enable`/`skin_enable`；
  `normalize_retouch_overrides()` 先拒绝非 bool、把引擎私有控制键从传送给外部 ppe 的 dict 剔除，再合并回 validated。
  `face_slim` 等 5 个几何键仍强制 0。输出 `metrics.retouch_submodules.{skin,contour,body_contour}`、`retouch_report`
  （`outer_contour_sculpt`、`body_curve_beauty`、`quality_gate.post_checks`、`identity_check`）；`retouch_quality_gate`
  为 driver 同款综合门（五官零映射 ≤1e-4、jac 0.70–1.78、chin≤0.6、人脸数不减、能量比 0.80–1.25、mean delta≤0.20）。
  `render.py` 同时给 `retouch_submodules`/`body_curve_beauty`；`p5_geometry` 保留为旧名别名。
- `vital_cream_rosy` 重调（仅此预设；其余预设不动，skin_protection 保持 0.72）：全局 temp 增量 +8→−8（planned temp 18→2）、
  vibrance 10→30、contrast 6→6（planned 6）、saturation 16→22；hsl orange planned −4/12、yellow −9/3；
  regions.skin exposure +.05→0（planned .08）、tint 4.5→4.0、temperature −8.5→−3.0、saturation −5.5→−5.0、highlights −3.0；
  另加 `regions.background` 补偿（planned temperature −4→−40、saturation −10→+15，deltas -36/+25）。这使
  “暖环境/净白透粉”在保持肤色 Lab 约束的同时与 `porcelain_rosy` 仍可区分。800×727 合成人像实测：
  `skin_lab_delta` 旧 da 2.961/db 4.477 → 新 **da 0.715 / db 0.333**（均满足 da +0.5~+1.8 / db≤+1.0；dL 约 1.9）；
  对 `porcelain_rosy` 的 CIEDE2000 区分度：梯度图 8.798、合成人像 3.055、暖室内 8.95，四图平均 4.529（batch 门 ≥3.0 通过；
  暖室内颜色门通过）。`PIPELINE_VERSION = photo-engine-pipeline-v3`（新原生 retouch 语义 + 新试算 digest）。
- `metadata_source_path`：`ProjectOpenReq` / `ExportImageReq` 新字段；`project.open` 校验供体路径并存 state；
  `export_project_image` 按 source_path 的像素/尺寸输出（不放大外部小图），元数据从供体（req 覆盖 > state > source）；
  输出目录/目标不得等于供体；`preserve_and_verify` 的 exif_report 加 `metadata_source_path`，data 加
  `metadata_source_path` / `metadata_source_sha256` / `metadata_source_unchanged`。已用真实 NEF 供体 + 1100×1000 无 EXIF PNG
  实测：输出 1100×1000（不是 5600×3728）、EXIF Make/Model/DateTimeOriginal/FNumber 等继承且 exif_report.ok=true。

### 文档与 Skill

- SKILL.md 收敛核心 SOP 为 `project.open`（可带 metadata_source_path）→ `portrait.retouch`（P6S skin→contour→body_contour，
  子模块开关/amount）→ `color.grade`/`color.apply`（逐张定制，试算看三图）→ `export.image`；明文写“本引擎不负责落雪合成，
  也不内置自动去路人功能”，外部工具去路人在引擎之前、加雪在引擎之后。旧的 cleanup/snow/batch 标为旧兼容维护，不删命令。
- README/PROTOCOL 同步原生 P6S、darktable 5.8 argv、RAW 全尺寸、FNumber、metadata_source_path、解耦与测试方法；Schema
  快照已重新导出。测试总数与新回归详见最终交付回复 / 全量 pytest 统计。

### 测试稳定性记录

- 本轮新增 17 项回归测试（raw argv/真实 RAW、FNumber/保留失败候选、trial digest、original_dimensions 回填、
  P6S 几何门/子模块开关/vital Lab、解耦与 metadata_source_path、phase6 既有项保持）；`pytest --collect-only` 共 200 项。
- 第一次干净 HEAD 全量（200 项，含新原生 P6S，耗时 48:33）为 199 passed / 1 failed：唯一失败
  `test_mcp_stdio.py::test_http_mode_forwards_to_running_daemon` 的 `_wait_health` 30 秒内未拿到 /health
  （daemon log 显示 30 秒左右刚启动完成，并非功能错误）。将该测试等待上限 30→120 秒（不改产品代码/超时语义），
  单独重跑 12.88 秒通过；随后在最终 HEAD 干净工作区重跑全量并再做 phase6，最终统计与 exit code 见交付回复。

## D-025（2026-12-29）第二轮审核收口 A/B：`vital_cream_rosy` 真实人像重调、口径统一与批量供体透传

依据：`<REVIEW_DOC_2>`。
（D-024 的 `vital_cream_rosy` 参数以合成人像为唯一验证、在真实人像上偏橘，本条以真实人像实测配方取代之。）

### A. 偏橘根因消融（3 张真实源，长边 1400，`run_color_stage`，`enforce_gate=True`）

- 基线 vital 实测（dL / da / db）：IMG_7873 +2.309 / +1.377 / +4.546；IMG_7837 +3.500 / +5.095 / +8.142；
  DSC_7588 +3.268 / +5.212 / +3.654（三张 db 均远超 1.0；IMG_7837、DSC 的 da 也超 1.8）。
- 在 `cream_warm_base` 上逐项叠加（db 增量，顺序 IMG_7873 / IMG_7837 / DSC_7588）：`grade_delta` 整体
  +2.65 / +3.13 / +1.31；拆到单键：`vibrance +30` 为 +2.67 / +2.58 / +1.67、`saturation +6` 为
  +0.87 / +1.01 / +0.52，而 `temperature -8` 单项是 −1.07 / −0.88 / −0.98（降温本身降 db）、`tint 0` 无影响。
  暖棕 `split_tone`（`#634b36` 阴影 + `#ffefd6` 高光，strength 16）替换底稿冷调：db +0.40 / +0.56 / +0.51、
  da +0.19 / +0.30 / +0.21；HSL 降橙黄抵消一部分（db −0.85 / −1.17 / −0.45）。
- `regions.skin` 增量只落在语义皮肤像素，对 YCbCr 肤色候选均值 db 仅 −0.11 / −0.27 / −0.47；
  `regions.background`（planned −40 / +15）对 db −0.52 / +1.37 / +0.13、对 da −1.30 / +0.26 / −0.11
  （IMG_7873 的明亮背景大量落入 YCbCr 候选，猛压冷同时拉低 da/db 并让雪/墙发青）。
- `skin_protection=0.72` 的真实作用（读 `region_color_engine.apply_designed_grade` + 实测）：只在全局
  `apply_grade` 之后、`regions` 之前，用 `GaussianBlur(skin_mask) × amount × 0.35` 与原因回混（amount 0.72
  时上限 0.252），随后 `regions.skin` / `regions.background` 直接叠加。实测 0.72 vs 0 对暖棕 split_tone 的
  db 贡献保留 98.5% / 97.0% / 87.4%（leave-one-out vs neutral 103.3% / 103.0% / 82.5%），对 `regions.skin`
  的 db 贡献几乎不变（−0.109 vs −0.113、−0.271 vs −0.282、−0.471 vs −0.494）。结论：主因是全局
  vibrance+saturation 叠在微暖底上，暖棕分离色调是次要推手；保护罩既护不住 split_tone，也完全不保护 regions 项。

### A. 新配方（仅改 `vital_cream_rosy`；planned 字典 SHA-256 `fb933410…`）

- `grade_delta`（相对底稿增量→planned 终值）：temperature −7.7→+2.3、tint +1.5→5.5、saturation −5.5→10.5、
  vibrance 0→0、contrast +9.5→+9.5、exposure +0.12→0.48、whites +8→21、highlights −3→−38、shadows +3→+3。
  `split_tone`（绝对值）：高光 `#ffe9c8` / 阴影 `#3a5268` / strength 18（去掉暖棕阴影）。
  `hsl_delta`（增量→终值）：orange 饱和 −22→−18 / 明度 +6→+14、yellow −24→−24 / +5、red −6→−2 / +1→+5、
  blue +28→+20、green +30→+30、cyan +20→+20。
  `regions_delta.skin`：temperature −11.2→−9.2、saturation −11→−7、tint +2.6→2.6、exposure +0.03→0.11、
  highlights −2→−10；`regions_delta.background`：temperature +7→+3、saturation +8→−2、highlights +2→−10、
  tint +3→3（温和微暖奶油背景，不再 −40 猛压冷或拉高饱和）；skin_protection 保持 0.72。
- 真实源 1400（修复前→修复后 dL / da / db）：IMG_7873 +2.309/+1.377/+4.546 → +8.299/+1.089/+0.654；
  IMG_7837 +3.500/+5.095/+8.142 → +9.765/+0.852/+0.648；DSC_7588 +3.268/+5.212/+3.654 →
  +8.527/+1.605/−0.020。三张 `color_quality_gate.pass=True`、`skin_protection=0.72/applied`、regions 均 applied；
  合成 astronaut 800×727：dL 6.299 / da 1.658 / db 0.905（亦达标）。
- SOP 顺序（`portrait.retouch` 默认 `P6S_正脸柔塑B` → `color.apply preset=vital_cream_rosy`，1600px 工作图、
  隔离 TEMP 项目）：IMG_7873 dL +8.290 / da +1.084 / db +0.648；IMG_7837 +9.761 / +0.842 / +0.636；
  两张 retouch 质量门与色彩门均通过（skin/contour/body_contour 三子模块与 regions 均 applied）、保护罩
  0.72/applied、planned 哈希一致、源 PNG SHA 未变。
- 暖色非皮肤道具（固定掩膜：原图 hue 10–65°、S≥0.35、V≥0.25，排除膨胀 15px 的语义皮肤）HSV 饱和度
  P95 / `S>0.85` 占比（修复前 → 修复后，附原图 / porcelain）：IMG_7873 raw 0.7835/0.21% → 基线
  1.0000/40.26% → 新 0.6518/0.00%（porcelain 0.6600/0.00%）；IMG_7837 raw 0.9495/10.91% → 基线
  0.9909/39.53% → 新 0.7444/0.00%（porcelain 0.8492/4.97%）；DSC_7588 raw 0.4384/0% → 基线 0.5945/0% →
  新 0.3819/0%（porcelain 0.3780/0%）。IMG_7837 面包 ROI（38.9% 面积命中暖色掩膜）：raw 0.9858/23.55% →
  基线 0.9389/45.79% → 新 0.7626/0.00%（porcelain 0.9236/24.11%）。
- 背景浅色中性掩膜（原图 `labels==background` 且 V>0.62、S<0.30）：IMG_7873（448,442px）b*<−3 且 a*<0
  占比 raw 39.38% → 基线 43.57% → 新 19.42%（porcelain 39.96%），色偏 da/db raw 0/0 → 基线 −1.54/−4.99 →
  新 +0.98/+1.32（porcelain −0.18/−1.10）；IMG_7837（38,975px）基线 −2.03/−1.05、新 +1.50/+0.93
  （porcelain −0.02/−1.73）；DSC_7588 仅 62px 浅色背景（暗窗），不具统计意义。新配方不再让雪/墙发青。
- 与 `porcelain_rosy` 区分度：测试三场景 `distinctness_report` mean ΔE00 = 3.851 / min = 3.318
  （outdoor 3.318、portrait 3.887、warm_interior 4.348），过 3.0/1.5 门；另在 test_export_resolution 的
  2400×1600 单图批次渐变场景上 ΔE00 = 3.385（中间候选曾只 2.793 不过门），4 场景 mean 3.735 / min 3.318；
  真实三图 mean ΔE00 = 2.954 / 2.401 / 1.936（软参考，如实记录），不再靠背景 −40 或拉高背景饱和硬凑。
- 测试升级：`tests/test_native_retouch_p6s.py` 保留 astronaut 断言并抽出统一契约断言；新增
  `test_vital_cream_rosy_offline_real_skin_patches`（2 个 320×320 真实肤色 patch，npz 内 JPEG q93 共
  69,628 B < 300 KB、无 EXIF；旧配方 da 5.455/5.601、db 4.821/2.211 → 新 da 0.825/1.461、db 0.024/−0.614）
  与 `test_vital_cream_rosy_real_portrait_skin_contract`（本机存在 3 个 working_full.png 时以长边 1400 实测，
  缺失则 `pytest.skip` 并注明仅本机冒烟数据可测）；`tests/test_editstack.py` 更新 vital 期望并新增
  `test_non_vital_builtin_presets_planned_hashes_unchanged`（cream_warm_base `1663ef39…`、natural_clear_base
  `4db2a726…`、porcelain_rosy `9ee32c33…` 与基线哈希全等，`_DEFAULT_RETOUCH` 不变）。
- 对照小样（新目录，未覆盖既有文件）：`<SMOKE_DIR>\output_dsh_native\_vital_preset_fix\
  vital_cream_rosy_修复前后真实人像对比.jpg`（2724×3366，1,741,435 B；三列=修复前/修复后/porcelain，
  三行=③④①，全构图等比带标注）。

### B. 口径与批量供体

- `presets.py` 的 `description`、`skills/photo-engine/SKILL.md` 第 5 节与 `docs/PROTOCOL.md` 统一写「相对底稿增量
  → 合并后 planned 终值」（`grade_delta` / `hsl_delta` / `regions_delta` 是增量，其余是终值）。
- `batch/approvals.finalize_batch` 新增 `metadata_source_for(im)`：`im.metadata_source_path`（非空）>
  `job.metadata_source_path`（非空）> `im["source"]`，并走 `validate_source_image`；用于 `preserve_and_verify`、
  resume 的 `verify_metadata_only` 与复用校验（供体变化会使旧 provenance 失效重渲）。provenance 保留
  `source_path`（像素源），新增 `metadata_source_path`；`retain_failed_verify` 增可选 `metadata_source_path`
  并写入 sidecar（`exif_report.metadata_source_path` 同步记录）。未改 Schema / 白名单 / 快照。
- 新单测 `tests/test_batch_approval.py::test_finalize_metadata_source_path_donor_priority_and_fallback`：
  item 供体、空串/缺省回落 `im.source`、job 级默认、item 覆盖 job、resume 用供体核验，全部通过。

## D-026（2026-12-29）第二轮审核任务 C：全尺寸导出耗时拆解（只测不改）与提速建议

依据同 D-025。**只测不改**：未改任何渲染数学、分辨率策略或缓存语义；临时 profiling 脚本在
`scratch/profile/export_profile.py`（scratch 已忽略、不入运行时；结果在 `scratch/profile/profile_*.json`）。
方法：`PHOTO_ENGINE_PROJECTS_DIR` / `PHOTO_ENGINE_RUNTIME_DIR` 指向 TEMP 下新目录（`pe_profile_fullres_*`），
源直接读只读 `working_full.png`（不经 darktable；真实 RAW 导出还需另加解码时间），用该图第三轮已验收的
`planned_grade` 与 contour preset，先在 1600px 建项目完成 `portrait.retouch` → `color.apply`，再执行真实
`export.image` 一次；monkeypatch 只包计时/内存快照，contour 另加仅限 `_sculpt_face_one` 的行级 trace（HEAD 行号）。
测试时主机另有其它应用 CPU 负载，下表是墙钟秒数，跨图绝对数有噪声，阶段结构与占比可信。

### 分阶段耗时（秒；DSC_7588 5600×3728=20.9MP / IMG_7873 6984×4660=32.5MP）

| 阶段 | DSC_7588 | IMG_7873 | 说明 |
| --- | ---: | ---: | --- |
| `export.image` 总计 | 243.89 | 274.56 | 均 ok、full_resolution、exif ok；dispatch 外壳 0.05 / 0.02 |
| └ `prepare_export_working`（PNG 解码+落缓存） | 11.51 | 10.53 | 不含 darktable |
| └ `render_project(max_side=None)` | 224.22 | 255.91 | 占导出 91.9% / 93.2% |
| 　├ 读工作图+哈希+resize 量化 | 2.50 | 3.38 | 读 PNG 0.97/1.32、resize 1.50/2.00 |
| 　├ **retouch 小计** | **146.18** | **124.84** | 占 render 65.2% / 48.8% |
| 　│　├ `skin`（`ppe.retouch_professional`） | 54.54 | 34.16 | |
| 　│　├ `contour`（`apply_face_curve_beauty`） | 29.86 | 22.41 | 其中 sculpt 10.03/6.40、sculpt 外 19.83/16.02 |
| 　│　│　├ ↳ NW 场（1/2–1/4 网格，行 363–411） | 1.96 | 0.64 | 占 sculpt 19.6% / 10.0% |
| 　│　│　├ ↳ 全分辨率雅可比/governor（行 412–452） | 2.36 | 0.81 | 占 sculpt 23.5% / 12.7% |
| 　│　│　└ ↳ remap+拷贝（行 453–463） | 0.13 | 0.15 | 占 sculpt 1.3% / 2.4% |
| 　│　├ `body_contour`（`apply_body_curve_smoothing`） | 36.77 | 44.88 | 其内 cv2.GaussianBlur 11.65 / 21.09（各 12 次） |
| 　│　└ retouch 其它（质量门重检/量化/缓存 PNG） | 19.52 | 15.12 | cache.save_png 4.91 / 7.27；quantize 0.59 / 1.00 |
| 　└ **color 小计**（`run_color_stage`） | **75.50** | **127.62** | 占 render 33.7% / 49.9% |
| 　　　├ 全局 `apply_grade`（全幅 16 键） | 28.63 | 72.31 | 占导出 11.7% / 26.3% |
| 　　　├ `regions.background` 二次 `apply_grade` | 12.85 | 16.11 | bbox 近全幅；蒙版 11.09M px(53.1%) / 25.98M px(79.8%) |
| 　　　├ `regions.skin` 二次 `apply_grade` | 1.68 | 1.10 | crop 2035×1925 / 1774×1675 |
| 　　　├ 颜色语义分割 `_person_labels` | 19.96 | 13.84 | mediapipe 全幅 |
| 　　　├ 保护罩/区域蒙版模糊（apply 内 3 次 GaussianBlur） | 1.65 | 4.31 | |
| 　　　├ apply_designed_grade 其它（crop/混合/裁剪/拷贝） | 5.35 | 10.36 | |
| 　　　└ 颜色指标（quality/grade_change/skin_lab_delta/mean dE00） | 5.78 | 10.12 | skin_lab 2.11/6.26、grade_change 1.12/1.68、mean_dE 1.26/1.51(2次)、quality 1.29/0.68；rgb_to_lab 合计 0.89/3.96(6次) |
| └ 写盘与核验小计 | 9.24 | 7.98 | save_rgb 0.99/1.14；preserve_and_verify 4.69/4.59（其中 preserve_metadata 4.17/4.09；全导出 read_metadata 合计 2.79/2.76 共 4 次、exiftool_version 0.37/0.35 共 2 次）；读回解码 3.34/2.06；sha256_file 0.22/0.18 |
| └ 其它（os.replace、Image.open、像素 SHA 等） | ≈0* | 0.14 | *DSC 的 `ce.read_rgb` 被计到 2 次（1 次嵌套在其它已计时段内），造成约 −1.1s 重复计时（≤0.5%），可忽略 |

模型推理（嵌套在上面各阶段内，**不重复累加**）：`ppe.detect_faces` 7 次 67.95s / 49.53s（单次最长 12.0s / 7.9s）；
`ppe.understand` 4 次 33.87s / 22.92s；`ppe.detect_landmarks` 4 次 6.53s / 10.36s。
内存（psutil `WorkingSet`）：导出前 350 / 402MB（进程峰值 766MB / 1171MB 来自 1600px 建项与模型加载）；
导出期间峰值 Working Set **3419MB / 4330MB**（采样：skin 后 768/1069MB、contour 后 907/1478MB、body 后 1179/1732MB、
color 后当前 RSS 回落至 717/805MB 但峰值已计入；导出返回后 RSS 回落至 ~100/44MB）。
峰值约为单幅 float32 影像（390MB）的 9–11 倍，来自多份全幅中间副本。

### 首要瓶颈根因

1. **全幅 float32 多遍重算**：render 占导出 92–93%，全尺寸像素上线性跑完整 retouch + color；其中 color 的全局
   `apply_grade`（16 键：WB → 曝光 → 高光/阴影/白/对比 → HSV 饱和 → HSL 6 色掩膜 → split_tone）单步就占
   IMG_7873 导出的 26.3%（72.3s），随后 background 区域又对近全幅 crop 再跑一遍 `apply_grade`（13–16s）；
   每一步都新建 390MB 级中间数组，是 6984×4660 比 5600×3728 更慢的主因。
2. **全分辨率模型推理重复调用**：一次导出里 detect_faces 7 次、understand 4 次、detect_landmarks 4 次
   （合计 ~108s / ~83s，嵌套于 skin、contour、质量门前后重检、body 与颜色语义分割）；而 contour 真正做形变的
   sculpt 只有 10.0s / 6.4s——contour 阶段 66–71% 的时间花在推理和全幅拷贝上。
3. **大核全幅辅助运算**：body 内 12 次 `cv2.GaussianBlur` 用掉 11.7–21.1s；contour 的 NW 场已降到 1/2–1/4
   网格（1.96 / 0.64s），但全分辨率雅可比二分（2.36 / 0.81s）、全幅 `distanceTransform`/feature mask 与多份
   `rgb.copy()` 仍按原尺寸；颜色保护罩/区域蒙版在 20–32MP 上做 sigma 30 级模糊（1.65 / 4.31s）。
4. 次要：颜色诊断指标 5.8–10.1s；retouch 阶段 PNG 缓存写盘 4.9–7.3s；exiftool 元数据读写+读回解码 7.8–9.2s。

### 可落地提速思路（不改输出像素；下一轮单独验证）

1. **导出链内推理复用/去重（收益最高、像素零改动，优先做）**：在 `render_project` 单次导出内以
   `(像素内容 SHA/缓冲身份, 参数)` 缓存 face boxes / landmarks / 语义标签，由 skin 报告把已检测的人脸框传给
   contour/body/质量门/颜色阶段，去掉对 `after_official`、`out_final` 的重复 detect_faces 与重复 understand；
   `exiftool_version()`（2 次）与 `read_metadata` 合并批量化。按本次数据预计从 ~108s / ~83s 降到 2–3 次必要推理，
   **省约 35–60s/导出（15–25%）**；风险：缓存键必须严格（只复用同一像素缓冲或完全相同输入；漂移检查保留一次
   独立检测），并补 metrics 等价回归。
2. **颜色/蒙版按“有效低频尺度”算**：(a) 颜色诊断指标（quality_gate / grade_change / skin_lab_delta /
   mean_delta_e00）改在确定性降采样图（如长边 1600–2048）上计算，输出像素完全不变，省 **4–8s（2–3%）**，
   风险是报告数值略漂移，需重标定阈值与测试期望；(b) 保护罩/区域 alpha 蒙版（sigma ≥1.2–30px 的平滑场）在 1/4
   尺度生成后双三次上采样，省 1–3s 与内存，需比对蒙版边缘像素；(c) 将 background 区域调整与全局 `apply_grade`
   融合成一次带空间权重的调色（或改写为全局增量 + 非背景反向补偿），可省 13–16s（5–6%），属于数学等价重排，
   必须逐像素对比（max abs diff=0 / ΔE00=0）后才可上线。
3. **轮廓/形体/皮肤 ROI 化与低频场降尺度**：`apply_face_curve_beauty` 把 `np.clip/copy`、feature mask、
   `distanceTransform`、curve mask 全部限制在人脸 ROI（四周足量 padding），质量门复用 face boxes 且纹理能量比只
   裁 ROI（省 10–15s，风险低）；body 的 12 次大核 GaussianBlur 在 1/2–1/4 网格计算后上采样（平滑场近似不变，
   预计省 8–15s）；skin（外部 `ppe.retouch_professional`，34–55s）下一轮可试 ROI/分块（脸部+皮肤区带 padding
   送入、羽化贴回），预计省 20–40s，但风险最高，必须逐张 1:1 与纹理能量门对照。轮廓全分辨率雅可比二分可先用
   粗网格估 α 再全分辨率只验最终 α（省 1.5–2s，但 governor 变化会改像素，需验证 α 相同）。
4. **可选关闭一次性全尺寸导出的 retouch PNG 阶段缓存**：省 5–7s + 峰值 IO；风险：重复导出/断点续导需重算，
   建议仅作为显式开关（默认保持缓存）。

综合预估（不含 darktable、需下一轮独立等价性验证）：先做 1 + 2a + 3 的低风险项，约可把 5600×3728 从 244s 降到
130–160s、6984×4660 从 275s 降到 150–190s；若再完成 skin ROI 与颜色合并重排，可进一步到约 90–130s。
本轮不改导出管线，仅为下一轮决策依据。

---

## D-027（Phase 6 之后的功能补充）：新增顶层独立 PySide6 只读监工窗口 `supervisor_gui`（不进无头核心、不碰共享 `.venv`）

### 背景与用户指令
用户明确要求：“两边都挂（豆包工作与 DSH 挂载瘦 Skill），加 PySide6 监工窗口，检查项目是否已在 GitHub 上开源、MIT 协议。”
此前架构原则是四件套无头优先、后期再加 PySide6 监工；同时 `phase6_check.py` 的 `no_gui_imports` 硬门要求
`src/`、`tests/`、`skills/`、`scripts/` 下所有 `.py` 不得出现行首 PySide6/PyQt import。本轮选择在不放宽该硬门的前提下落地监工窗口。

### 决策
1. **目录隔离**：GUI 代码放在仓库顶层独立包 `supervisor_gui/`（`_qt.py`、`viewmodel.py`、`app.py`、`__main__.py`、`launch_supervisor.bat`）。
   无头管线、Daemon、MCP stdio、总线命令与 Schema 快照 100% 不变；`no_gui_imports` 原样全过。
   `tests/test_supervisor_gui.py` 只用纯 Python `viewmodel` 加 `subprocess` 调 `python -m supervisor_gui --self-test`，测试文件自身也断言零 Qt import 行。
2. **纯监工定位，非“大脑”**：只读 `state.json`（缺失时读 `.bak` 并标红提示）、`job.json`、`proposals.json`、`preview-manifest.json`、
   `final-report.json`、`cache/retouch_*.json` 与已生成的 `previews/*.jpg`。`state_token` 直接调用官方轻量 `photo_engine.tokens.compute_state_token`
   （仅标准库，无重型模块加载），保证与引擎 100% 一致。不提供自动选方案、不调用 `dispatch`、不写任何状态文件、不删残留锁。
3. **PySide6 不进共享 `.venv`**：用 `pip --target`（`--no-compile --only-binary=:all:`）把 `PySide6-Essentials 6.12.1` 安装到仓库外独立目录
   `<DEV_ROOT>\pydeps\pyside6`。安装前后对 `.venv` 全部 1426 个文件做 `(size, mtime_ns)` 快照比对，结果新增 0、删除 0、变更 0。
   `_qt.py` 按环境变量 `PHOTO_ENGINE_PYSIDE6_DIR` → 外部默认目录 → `.pyside6_lib`（gitignored）顺序定位，缺失时给出明确命令而不自动联网安装。
4. **Windows 进程安全与性能红线**：
   - `BUSY.lock` 持有者存活检查只用 `psutil.pid_exists`，**严禁 Windows 上的 `os.kill(pid, 0)`**（Windows CPython 的 `os.kill` 除 Ctrl 事件外一律走 `TerminateProcess`，会误杀引擎进程），并有 monkeypatch `os.kill` 抛错的测试守护。
   - 进程监控两阶段采集：先只取 `(pid, name)` 筛 `python*` 进程，再对这些进程查 `cmdline()`，最后只对匹配 `photo_engine` 的 0–3 个进程读 `memory_info()`。
     踩坑实证：对全系统 506 个进程在 `process_iter` 里直接带 `memory_info` 会触发休眠的大内存进程（如视频生成 worker）物理工作集换页，单次耗时 7 秒；
     改为两阶段后采集约 1 秒级且放到后台 daemon 线程执行，通过 Qt 信号回主线程刷新，界面更新 <150ms，自动刷新不卡界面。
   - 自检临时探针子进程用 `_base_executable` 避免 `.venv` 重定向器多派生一层子进程，stdio 全指向 `DEVNULL`（防止子进程继承外层管道句柄导致调用方管道等待），
     清理只针对自己创建的 `Popen` 句柄 `terminate/wait`，绝不遍历全进程 cmdline 去批量杀进程。
5. **离屏渲染字体与视觉验收**：Qt `offscreen` 在 Windows 上默认用 FreeType 且不自动扫 `C:\Windows\Fonts`，导致 UI 中文全变方框；自检模式在构造
   `QApplication` 前设置 `QT_QPA_FONTDIR`，并按 `QFontDatabase` 实际安装字体在 `Microsoft YaHei UI` → `Microsoft YaHei` → `Noto Sans SC` → `SimHei` 中选字。
   已多次 `grab()` 生成 1560×960 真截图并由豆包亲自看图检查：修复了长无空格路径撑宽 `QFormLayout`、双行 `QTreeWidgetItem` 与固定行高重叠、底部按钮被压缩、
   全局 `QWidget` 背景色在标签下形成补丁块、`✔` 字形缺失等排版缺陷；测试新增 7 项。

