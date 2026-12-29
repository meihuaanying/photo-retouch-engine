# 公开版发布与隐私说明

本仓库是 `photo-retouch-engine` 的公开开源发布版（MIT License），通过 `skimage.data.astronaut()`（NASA 公有领域）与纯数学合成样本保持完整测试能力，不包含任何私人照片、第三方被摄者肖像或本机私有路径。

## 发布基线

- 内部开发基线：包含原生 P6S 皮肤/轮廓/形体修容、第二轮调色收口、全尺寸 EXIF 供体核验与顶层只读 `supervisor_gui` 监工窗口的稳定快照。
- 公开历史：**全新孤立单提交历史**（`main` 分支仅一个 root commit），**绝不携带内部提交历史**，从根上杜绝旧提交中曾出现过的测试位图样本被翻出。

## 公开版相对内部开发版的差异（仅测试夹具与路径配置，引擎 `src/` 与 Schema 完全一致）

1. **删除真人肤色裁剪 `.npz` 测试样本**：改用 `tests/synthetic_skin.py` 按固定随机种子实时生成的 320×320 **非人脸肤色/纹理数组**（无照片像素、无五官）：
   - 非人脸纹理校准回归阈值 `da ∈ [2.0, 2.9]`、`db ∈ [0.8, 2.2]`：当前 `vital_cream_rosy` 实测约 `da 2.40~2.52 / db 1.53~1.78`，而旧橘蜡配方实测 `da 3.58~5.98 / db 3.67~7.53`，回归区分余量充足；
   - 同时断言非人脸输入下 `skin_protection` 如实报告 `status == "not_applicable"`（不谎称启用了人脸保护罩）。
2. **严格保护罩契约改由公有领域人像承接**：`test_vital_cream_rosy_real_portrait_skin_contract` 使用 `skimage.data.astronaut()`（`scikit-image` 离线自带）在三档分辨率上原样执行 `_assert_vital_contract`（`0.5 ≤ da ≤ 1.8`、`db ≤ 1.0`、`skin_protection.status == "applied"`、`color_quality_gate.pass == True`），在任何机器上都运行而不再 `skip`。
3. **默认保护目录改为通用占位**：`configs/default.yaml` 保留 **6 条**不可被 local/env 清空的默认保护底线（`Z:/protected_examples/...`），不包含任何真实人名或私人盘符路径。使用者请通过 gitignored `configs/local.yaml` 或环境变量 `PHOTO_ENGINE_PROTECTED_DIRECTORIES` 追加自己的原片保护目录。
4. **本机专用审计基线文件不纳入公开发布**：内部使用的 `integrity_baseline.json`、`E2E_REPORT.json` 和 `phase0`–`phase5` 本机路径审计脚本面向内部机器基线，不在公开仓库中提供；`scripts/verify/run_full_pytest.py` 与 `phase6_check.py` 保留（`tests/test_phase6_robustness.py` 覆盖其异常隔离与路径词法比较逻辑）。
5. **Skill 中 MCP 配置模板使用占位符**：`SKILL.md` 第一个 JSON 块中的 `{PYTHON}`（Python 解释器绝对路径）与 `{REPO}`（仓库绝对路径）由使用者在客户端 MCP 配置中替换；对应测试会把占位符替换为当前 `sys.executable` 与本检出目录再断言文件存在。
6. **相机 RAW 测试可选化**：3 个依赖特定型号 `.NEF` / `.CR3` 文件的测试改读 `PHOTO_ENGINE_TEST_RAW_DIR`（默认 `<repo>/sample_raw`），提供样本则运行，未提供则仅这 3 项 `skip`。

## 使用者外部依赖提示

核心修容与调色算法以只读方式调用姊妹开源技能 **`photo-grade-retouch`** 的 Python 模块（引擎不重复打包其外部依赖）。要跑通全部 211 项测试，请先：

```bash
git clone https://github.com/meihuaanying/photo-grade-retouch.git
```

然后在你的 `configs/local.yaml`（不会提交）或环境变量中设置：

- `engine.pgr_scripts_dir` 或环境变量 `PGR_SCRIPTS_DIR` = `<photo-grade-retouch 克隆目录>/scripts`（必须包含 `photo_workflow.py`）；
- `darktable-cli` 路径（RAW 解码，可通过环境变量 `PHOTO_DARKTABLE` 或 `skill_config_path` 指向的 JSON 中 `darktable_cli` 字段指定）；
- `exiftool` 路径（EXIF 核验，通过 `skill_config_path` 指向的 JSON 中 `exiftool` 字段指定）；
- `src/` 与上述 `scripts/` 绝不写入 `.pyc`（仓库已统一禁用字节码写入）。
