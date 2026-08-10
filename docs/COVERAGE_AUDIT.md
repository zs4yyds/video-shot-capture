# 测试覆盖一致性审计报告

审计日期：2026-08-07

本报告交叉核对四条证据线：

1. REQUIREMENTS.md §13 验收标准（29 条）
2. UI_TESTING.md 功能链路用例（43 条）
3. 自动化测试 tests/（113 个，全部通过）
4. 离屏流程截图场景 docs/screenshots/flow/（82 个，267 步，全部断言通过）

## 1. 概览

| 维度 | 数量 | 状态 |
| --- | --- | --- |
| REQUIREMENTS §13 验收标准 | 29 | 无空白项 |
| UI_TESTING 功能链路用例 | 43 | 34 条有流程场景，6 条 Windows 实机专属，3 条部分（真实平台行为） |
| 自动化测试 | 113 | 全部通过，ruff 无告警 |
| 流程截图场景 | 82（267 步） | 全部断言通过，截图索引完整 |
| 场景完整性校验 | verify_flow_screenshots.py | 通过 |

## 2. 验收标准 ↔ 证据矩阵

| §13 | 验收标准 | 自动化测试（代表） | 流程场景（代表） | 状态 |
| --- | --- | --- | --- | --- |
| 1 | 源码启动主窗口 | test_ui_*（MainWindow 创建） | main-flow | ✅ |
| 2 | suite 经宿主入口启动 | — | —（windows_acceptance.ps1 UI-43） | Windows（Wine 已验授权层） |
| 3 | standalone 独立启动免授权 | test_cli_subprocess_smoke | —（windows_acceptance.ps1 UI-03） | Windows（EXE 未验） |
| 4 | suite 未授权拒绝进入 | — | auth-failed（外观存证）+ Wine 缺授权拒绝 | Wine ✅（真机仍建议复核） |
| 5 | 导入单个视频 | test_ui_detection_strips_and_export | main-flow | ✅ |
| 6 | 批量导入多个视频 | test_batch_detect_one_failure_continues | batch-detect | ✅ |
| 7 | 添加文件夹一层递归 | test_collect_videos_recurses_one_level | folder-import | ✅ |
| 8 | 六种检测策略 | test_detect_*、test_ffmpeg_scene_real_detection、test_scenedetect_detects_synthetic_cuts | scenedetect、scenedetect-adaptive、ffmpeg-scene、combined-strategy | ✅ |
| 9 | 切换策略得到对应结果 | test_strategy_switch_redetect | strategy-redetect | ✅ |
| 10 | 灵敏度可调且结果变化 | test_sensitivity_*、test_custom_sensitivity_* | params-preset | ✅ |
| 11-12 | 最小片段时长过滤/边界并入 | test_merge_cuts_* | min-segment | ✅ |
| 13 | 每视频展示首帧横排 | test_thumbnail_real_load | main-flow、batch-switch-results | ✅ |
| 14 | 点击片段展示候选帧 | test_real_click_card_generates_candidates | main-flow | ✅ |
| 15 | 候选帧默认 2 秒/改间隔 | test_candidate_sampling_*、test_candidate_interval_regenerates | interval-change | ✅ |
| 16 | 首帧过滤与回退提示 | test_first_filter_*、test_first_filter_real_fallback | first-filter-fallback、filter-thresholds | ✅ |
| 17 | 点击缩略图放大预览 | test_preview_dialog_loads_frame、test_real_double_click_opens_preview | preview-flow、candidate-preview、preview-nonmodal | ✅ |
| 18 | 勾选多帧导出 JPG/PNG | test_export_png_*、test_format_switch_exports_png | png-export、format-switch-back-jpg | ✅ |
| 19 | 文件名/同名避让 | test_safe_filename_*、test_export_all_first_frames | dedup-export、export-again-after-done | ✅ |
| 20 | 同时间戳只落一张 | test_export_png_and_same_timestamp_dedup | dedup-ui | ✅ |
| 21 | 导出限当前视频/勾选保留 | test_cross_video_selection_preserved | cross-video、candidate-selection-across-segments | ✅ |
| 22 | 导出失败不中断+日志 | test_export_partial_failure_continues | export-failed | ✅ |
| 23 | 参数变更禁用导出/重检恢复 | test_param_change_disables_export、test_redetect_restores_export | redetect、export-stale-prompt | ✅ |
| 24 | ffmpeg 缺失禁用并提示 | test_ffmpeg_missing_disables_strategy | ffmpeg-missing | ✅ |
| 25 | 预设保存/加载/删除 | test_preset_ui_crud、test_preset_duplicate_overwrites | preset-load-delete、preset-restart-persist | ✅ |
| 26 | 批量进度/成功/失败/取消清晰 | test_batch_detect_one_failure_continues、test_batch_progress_and_finish_state | batch-detect、batch-cancel-mid、mixed-queue-states | ✅ |
| 27 | 取消不误标完成/已导出 | test_export_cancel_*、test_detect_cancel_finish_state | export-cancel、progress-after-cancel | ✅ |
| 28 | 重开不保留结果、设置预设保留 | test_settings_ui_persistence_roundtrip、test_results_not_persisted_across_restart | settings-restart、results-not-persisted、preset-restart-persist | ✅ |
| 29 | 状态/输出目录遵守宿主环境变量 | test_output_dir_state_dir_env_mapping | env-vars | ✅ |

## 3. UI_TESTING 43 条链路状态

详细映射见 [SCENARIO_MATRIX.md](screenshots/flow/SCENARIO_MATRIX.md)。

- ✅ 有流程场景：34 条
- 🟡 部分（真实平台行为需 Windows）：UI-38（网络盘卡死）、UI-39（真实只读权限）
- 🔒 Windows 实机专属：UI-01/02/03/41/42/43
- 说明：UI-40 宿主环境变量已由 env-vars 场景覆盖（✅）

## 4. 缺口与原因

| 缺口 | 原因 | 现有兜底 |
| --- | --- | --- |
| suite 授权真实拦截/放行 | Wine 下已验（测试私钥）；生产授权体系需真机 | windows_acceptance.ps1 UI-01/02、wine-validation.md |
| standalone EXE 启动 | 无 Windows 运行环境 | windows_acceptance.ps1 UI-03 |
| suite EXE 自检/宿主联动 | 无 Windows 运行环境 | windows_acceptance.ps1 UI-41/42/43 |
| 真实网络盘卡死 | 离屏/Wine 均无法模拟真实网络盘 | read-timeout 场景 + UI-38 手动步骤 |
| 真实只读目录权限 | root 环境绕不过 chmod | write-failures/open-output-dir-failed 模拟 + UI-39 |
| 原生文件对话框真实交互 | 离屏无法驱动原生对话框 | 外观存证 25-native-file-dialog + Windows 手动 |

## 5. 结论

四条证据线一致：REQUIREMENTS §13 的 29 条验收标准没有空白项；离屏可验证的功能链路
全部有自动化测试与流程截图双重证据；剩余缺口均收敛为 Windows 实机专属或真实平台行为，
已有 windows_acceptance.ps1 与 UI_TESTING.md 手动清单兜底，不属于“遗漏的测试点”。

复现命令：

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests -q
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/ui_flow_capture.py
.venv/bin/python scripts/verify_flow_screenshots.py
PROXY=http://127.0.0.1:7897 ./scripts/wine_validate.sh   # Wine 模拟 Windows 验证（详见 docs/wine-validation.md）
```
