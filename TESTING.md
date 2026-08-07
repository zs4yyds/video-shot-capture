# 视频分镜取帧 测试文档

本文档基于当前已实现功能（v0.4.9）编写，作为自动化测试与人工验收的依据。
真实桌面 UI 的可执行功能链路用例见 [UI_TESTING.md](UI_TESTING.md)。

## 1. 测试环境与命令

本机开发环境为 Linux（offscreen Qt）。运行方式：

```bash
source dev/linux-env.sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests -q     # 全部自动化测试
.venv/bin/python -m ruff check src tests scripts                   # 静态检查
.venv/bin/python -m video_shot_capture.app --self-check            # 运行环境自检
```

当前基线：113 个自动化测试全部通过，ruff 无告警。

## 2. 功能清单与测试矩阵

状态说明：
- `自动化`：已有 pytest 覆盖。
- `部分`：逻辑有覆盖，但 UI 交互或边界未全覆盖。
- `手动`：需要人工在界面验证。
- `Windows`：需要 Windows 实机验证。

### 2.1 启动、模式与授权

| 功能点 | 验收要点 | 状态 | 说明 |
| --- | --- | --- | --- |
| 源码启动主窗口 | 可创建主窗口并显示 | 部分 | 测试创建了 `MainWindow`，未验证真实窗口显示 |
| standalone 模式 | 不校验授权直接进入 | 部分 | self-check 断言 `authorization_required=false`（`test_self_check_reports_full_access_license_policy`），真实 EXE 未验证 |
| suite 模式授权 | 有授权文件且有效才进入 | Windows | 未自动化；需 Windows 实机验证 |
| 授权全量放行策略 | `license_policy=full_access`、strict 默认关闭 | 自动化 | `test_self_check_reports_full_access_license_policy` |
| 授权环境变量真值表 | AUTH_REQUIRED/STRICT 各取值、无 features 放行/严格拒绝 | 自动化 | `test_authorization_env_truth_table` |
| `--self-check` | 输出 opencv/ffmpeg/目录/授权状态 | 自动化 | 函数级 + 子进程冒烟（`test_cli_subprocess_smoke`） |
| CLI 子进程 | `--machine-code`/`--self-check` 真实进程返回 | 自动化 | `test_cli_subprocess_smoke` |
| `--machine-code` | 输出当前机器码 | 自动化 | `test_machine_code_format`（格式断言）；命令输出未走真实子进程 |

### 2.2 视频队列与导入

| 功能点 | 验收要点 | 状态 | 说明 |
| --- | --- | --- | --- |
| 添加单个/多个视频 | 支持 mp4/mkv/mov/webm/avi/m4v，去重 | 部分 | `test_ui_detection_strips_and_export` 走内部添加路径；对话框流程未测 |
| 添加文件夹 | 导入根目录+第一层子目录，不递归更深层 | 自动化 | `test_collect_videos_recurses_one_level` |
| 跳过隐藏/系统/不支持文件 | 不进入队列 | 部分 | Linux dotfile 已覆盖（`test_collect_videos_skips_hidden_files`）；Windows 属性需实机 |
| 重复文件去重 | 同一路径不重复入队 | 自动化 | `test_add_paths_dedup` |
| 移除所选 | 可移除；检测中/导出中禁止移除 | 自动化 | `test_remove_and_clear`、`test_detect_busy_blocks_remove`、`test_export_busy_blocks_remove` |
| 清空列表 | busy 时禁止清空 | 自动化 | `test_clear_busy_blocked` |
| 空队列按钮状态 | 无文件时检测/导出/取消禁用，添加后恢复 | 自动化 | `test_empty_queue_button_state` |
| busy 禁用参数面板 | 检测/导出期间参数控件禁用 | 自动化 | `test_busy_disables_param_controls` |
| 行状态展示 | 等待/检测中+进度/已分段/已过期/失败/已取消 | 部分 | 状态机部分覆盖，批量进度未测 |
| 切换视频 | 中间区切换到该视频片段结果 | 部分 | `test_ui_detection_strips_and_export` 间接覆盖 |

### 2.3 镜头切换检测

| 功能点 | 验收要点 | 状态 | 说明 |
| --- | --- | --- | --- |
| 直方图差异策略 | 阈值判定切换点 | 自动化 | `test_detect_histogram_cut` |
| 像素/边缘差异策略 | 阈值判定切换点 | 自动化 | `test_detect_edge_cut` |
| ffmpeg scene 策略 | 调用随包 ffmpeg 检测；取消/超时正常 | 自动化 | `test_ffmpeg_scene_real_detection`（真实 ffmpeg）、`test_ffmpeg_cancel_raises_interrupted` |
| 组合策略 | 并集合并 + 各自阈值 | 自动化 | `test_combined_uses_per_strategy_thresholds` |
| ffmpeg 缺失 | 策略禁用并提示，其他策略可用 | 自动化 | `test_ffmpeg_missing_disables_strategy` |
| 策略切换 | 同一视频得到对应结果 | 自动化 | `test_strategy_switch_redetect`（切换后重检并恢复导出） |
| 灵敏度低/中/高 + 数值 | 档位与数值框联动、自定义值恢复 | 自动化 | `test_sensitivity_level_syncs_spin_and_settings`、`test_custom_sensitivity_restored_and_switches` |
| 灵敏度影响结果 | 阈值变化后片段数变化 | 部分 | 算法层有阈值用例，UI 联动结果未测 |
| 最小片段时长 | 短片段并入前一片段、覆盖完整时间轴 | 自动化 | `test_merge_cuts_short_segment_merged`、`test_merge_cuts_filters_invalid_boundaries` |
| 检测当前/全部/取消 | 状态、进度、失败、取消正确；失败不中断批量 | 自动化 | 单失败不中断、取消快照恢复、取消完成态、整体进度与完成态（`test_batch_progress_and_finish_state`，对象级） |
| 真 QThread 检测生命周期 | 线程启动→完成→清理；busy 关窗取消并清理 | 自动化 | `test_detect_thread_lifecycle`（成功路径）、`test_busy_close_cancels_and_cleans_up`；旧 worker 信号交错未覆盖 |
| 空态提示框 | 无视频/无选中时提示 | 自动化 | `test_empty_selection_prompts` |
| 参数变更标记过期 | 导出按钮禁用，重检后恢复 | 自动化 | `test_param_change_disables_export`、`test_redetect_restores_export` |
| 参数变更只影响当前视频 | 其他视频结果不标记过期 | 自动化 | `test_param_change_only_marks_current_video` |

### 2.4 读帧健壮性（实现新增能力）

| 功能点 | 验收要点 | 状态 | 说明 |
| --- | --- | --- | --- |
| 读帧超时保护 | 网络盘/损坏文件不永久挂死 | 自动化 | `test_extract_stream_stops_after_timeout`、`test_find_first_timeout_propagates` |
| 取消停止解码 | 取消后不再解码剩余帧 | 自动化 | `test_extract_stream_honors_cancel`、`test_export_cancel_does_not_count_remaining_as_failed` |
| 读帧队列有界 | 慢消费时内存不无限增长 | 自动化 | `test_timed_reader_queue_is_bounded` |
| seek 偏差校验 | 持续超差返回失败而非静默错误帧 | 自动化 | `test_extract_frame_rejects_consistently_bad_seek`、`test_extract_stream_validates_seek` |
| 中文路径临时副本 | Windows 非 ASCII 路径可读；缓存引用计数/退出清理 | 部分 | `test_path_needs_temp_copy_is_platform_aware` 仅平台判断，Windows 行为需实机 |
| 临时副本缓存行为 | 复制/复用/引用计数/退出清理 | 自动化 | `test_temp_copy_cache_reuse_and_cleanup` |

### 2.5 片段、候选帧与预览

| 功能点 | 验收要点 | 状态 | 说明 |
| --- | --- | --- | --- |
| 片段首帧横排展示 | 序号+缩略图+时长 | 自动化 | `test_thumbnail_real_load`（真实视频缩略图加载为 pixmap） |
| 点击片段 | 高亮 + 懒生成候选帧 | 自动化 | `test_real_click_card_generates_candidates`（QTest 真实鼠标点击） |
| 候选帧采样 | 默认 2 秒、含首帧、可配置间隔 | 自动化 | `test_candidate_sampling_includes_first_and_steps`、`test_candidate_interval_regenerates` |
| 首帧过滤 | 跳过黑场/过亮/模糊；无合格帧回退并提示 | 自动化 | `test_first_frame_filter_skips_black_and_bright`、`test_first_filter_real_fallback`（全黑视频真实回退）、`test_first_filter_fallback_logged` |
| 缩略图异步生成 | 任务 generation 失效、clear 后旧任务不生效 | 自动化 | `test_thumbnail_scheduled_after_generation_assigned` |
| 勾选与全选 | 首帧/候选帧多选、全选当前行 | 部分 | `test_strip_select_all` 覆盖全选；导出按钮刷新有测试 |
| 放大预览 | 双击打开预览窗口 | 自动化 | `test_preview_dialog_loads_frame`（加载）、`test_real_double_click_opens_preview`（QTest 双击打开）；预览已改为非模态 |
| 勾选后导出按钮 | 勾选即启用，取消勾选即禁用 | 自动化 | `test_export_button_refreshes_after_toggle` |

### 2.6 导出

| 功能点 | 验收要点 | 状态 | 说明 |
| --- | --- | --- | --- |
| 导出所选 | 导出勾选的首帧+候选帧 | 自动化 | `test_ui_detection_strips_and_export` |
| 导出全部首帧 | 一键导出当前视频全部首帧 | 部分 | `test_export_all_first_frames` 走函数层，未走 `export_all_first_frames` 按钮路径 |
| JPG/PNG 格式 | 格式切换生效，默认 JPG | 自动化 | `test_export_png_and_same_timestamp_dedup`（PNG 落盘）、`test_format_switch_exports_png`（界面切换导出） |
| 流式导出 | 解码一帧写一帧，内存有界 | 自动化 | `test_extract_stream_*` 系列 |
| 取消导出 | 已导出计数正确，剩余不计失败，不误标完成 | 自动化 | `test_export_cancel_does_not_count_remaining_as_failed`、`test_export_stop_iteration_on_cancel_not_failed` |
| 单帧失败不中断整批 | 失败帧计失败，继续后续 | 自动化 | `test_export_partial_failure_continues`、`test_export_failure_logged` |
| 文件名规则 | 视频名+片段序号+时间戳+类型 | 自动化 | `test_export_all_first_frames` 断言落盘文件名（`片段01`/`首帧`/`000.000`） |
| 同名自动避让 | `_2`、`_3` | 自动化 | `test_safe_filename_and_unique_output` |
| 同时间戳去重 | 首帧与候选帧同时间戳只落盘一张 | 自动化 | `test_export_png_and_same_timestamp_dedup` |
| 保留设备名/长名清洗 | Windows 保留名、超长名处理 | 自动化 | `test_safe_filename_reserved_and_long_names` |
| 输出目录 | 默认 Downloads/宿主子目录；可自定义；可打开 | 部分 | 自定义输出目录在测试中使用，选择/打开对话框未测 |
| 导出中禁止移除视频 | 正在导出的视频不可从队列移除 | 自动化 | `test_export_busy_blocks_remove` |
| 导出范围限当前视频 | 切换视频后勾选状态按视频保留 | 自动化 | `test_cross_video_selection_preserved` |
| 空选择导出 | 无勾选时 ok=0/failed=0、不落盘 | 自动化 | `test_export_empty_selection` |

### 2.7 设置、预设与日志

| 功能点 | 验收要点 | 状态 | 说明 |
| --- | --- | --- | --- |
| 设置持久化 | 关闭重开后参数保留 | 自动化 | `test_settings_round_trip`、`test_settings_ui_persistence_roundtrip`（重建窗口恢复） |
| 预设加载 ffmpeg 缺失 | 自动回退策略并提示 | 手动 | 未自动化（代码有回退逻辑） |
| 参数预设（UI） | 保存/加载/删除 | 自动化 | `test_preset_ui_crud` |
| 界面日志 | 检测/导出/失败/取消信息可见 | 自动化 | `test_warning_bridge_reaches_log`、`test_export_failure_logged`、`test_log_newline_sanitized` |
| 日志文件 | 写入状态目录，失败可见告警 | 自动化 | `test_log_file_written`（内容落盘）、`test_log_write_failure_visible`（写失败界面提示） |
| 设置保存失败 | 界面提示且不刷屏 | 自动化 | `test_settings_save_failure_notice` |
| 参数预设（UI） | 保存/加载/删除；空名不保存；同名覆盖 | 自动化 | `test_preset_ui_crud`、`test_preset_empty_name_not_saved`、`test_preset_duplicate_overwrites` |
| 损坏配置回退 | settings/presets 非法 JSON 回退默认 | 自动化 | `test_corrupt_settings_and_presets_fall_back` |

### 2.8 集成与构建

| 功能点 | 验收要点 | 状态 | 说明 |
| --- | --- | --- | --- |
| tool.json manifest | 版本/入口/授权开关正确 | 自动化 | `test_tool_manifest_consistent`（版本一致 + AUTH_REQUIRED=1） |
| 宿主环境变量映射 | `VIDEOCLEAN_OUTPUT_DIR/TOOL_STATE_DIR/DATA_DIR` 生效，suite 子目录 | 自动化 | `test_output_dir_state_dir_env_mapping` |
| frozen 数据目录回退 | 安装目录不可写时回退 LOCALAPPDATA | 自动化 | `test_data_dir_frozen_fallback` |
| ffmpeg 查找优先级 | 随包 bin 优先于 PATH | 自动化 | `test_ffmpeg_path_prefers_bundled_bin` |
| 打开输出目录失败提示 | mkdir 失败弹窗提示 | 自动化 | `test_open_output_dir_failure_warns` |
| warning 回调生命周期 | 窗口关闭后全局回调复位 | 自动化 | `test_warning_callback_reset_on_close` |
| sync_suite | 同步 tool.json + 构建产物，目标保护 | 自动化 | `test_sync_suite_e2e`（manifest+目标保护）、`test_sync_suite_copies_build_dir`（构建产物复制） |
| build-windows.ps1 | suite/standalone 目录包构建 | Windows | 未执行 |
| PyInstaller 产物启动 | EXE 启动 + `--self-check --result-json` | Windows | 未执行 |

## 3. 自动化测试清单（113 个）

核心逻辑（tests/test_core.py）：

- 检测：直方图/边缘/组合阈值、merge_cuts 边界与短片段合并
- 采样：候选帧含首帧与间隔步进
- 过滤：黑场/过亮/模糊帧判定
- 文件夹：一层递归、深层不导入、非视频跳过
- 文件名：清洗、保留名、长名、唯一输出避让
- ffmpeg：取消抛 InterruptedError、时长探测回退
- 抽帧：不支持 POS_MSEC 接受首帧、持续坏 seek 返回失败、读超时传播
- 读帧：有界队列、流式超时即停、取消停止解码、批量 seek 校验
- 导出：取消不计剩余失败、生成器内部取消路径、PNG 落盘、同时间戳去重、导出全部首帧（函数层）、单帧失败不中断、落盘文件名格式
- 自检：授权策略字段断言
- 预设/设置：预设保存/加载/删除、设置保存→加载 round-trip
- 环境：宿主环境变量映射、tool.json manifest 一致性、机器码格式、sync_suite 端到端
- 导入：隐藏文件跳过（Linux dotfile）、授权环境变量真值表

UI/集成（tests/test_ui.py）：

- 检测→首帧/候选帧条带→导出主链路
- 导出 worker 失败仍收尾、导出完成回主线程
- 全选、移除/清空
- 缩略图 generation 调度
- 灵敏度档位/自定义值联动
- 勾选后导出按钮刷新
- 警告桥接写入界面日志
- 参数变更禁用导出、ffmpeg 缺失禁用策略
- 批量检测单失败不中断
- 候选帧间隔修改重新生成、首帧过滤回退日志、真实全黑视频回退
- 重检恢复导出、跨视频勾选保留、预览对话框真实加载、添加去重、导出失败日志
- 检测取消快照恢复、参数变更只影响当前视频、日志文件写盘、缩略图真实加载
- 策略切换后重检、界面格式切换导出 PNG、导出中禁止移除、日志换行清洗、设置/日志写失败提示、预设 UI CRUD、取消完成态
- 设置 UI 重建闭环、批量进度/完成态、检测中禁止移除、QTest 真实点击卡片生成候选帧
- 真 QThread 检测成功路径
- 按钮状态机（空队列/busy 禁用）、清空 busy 拦截、空态提示、打开输出失败提示、warning 复位、预设空名
- 损坏配置回退、frozen data_dir 回退、ffmpeg 随包优先级、临时副本缓存、空选择导出、CLI 子进程冒烟
- 预设同名覆盖、sync_suite 构建产物复制
- 导出目录自动创建、特殊字符文件名、日志按日期命名、批量切换结果、预设重启保留、混合队列状态
- 端到端分段时间正确性、导出图片可解码且尺寸正确
- 组合策略覆盖单策略、全黑视频单片段、极短视频、PNG 导出有效性
- 灵敏度影响分段数、过滤阈值边界、长间隔候选帧只含首帧
- QTest 双击打开预览（非模态）、busy 关窗取消并清理
- 真实 ffmpeg scene 检测、保留名导出、行状态文本、混合添加跳过日志、卡片标题/时长、重启不保留结果、中文路径端到端

## 4. 未覆盖项（建议补齐）

自动化缺口（按优先级）：

1. 添加文件/文件夹的原生对话框流程（QFileDialog 无法 offscreen 自动化，建议 Windows 手动）。
2. 真 QThread：取消与旧 worker 信号交错、worker 删除顺序（成功路径、busy 关窗已覆盖）。
3. Windows 属性隐藏/系统文件（Linux dotfile 已覆盖）。
4. 随包 ffmpeg 的 scene 检测真实流程（取消/缺失禁用已覆盖）。
5. 子目录权限异常跳过。

## 5. Windows 发布前手动验证清单

1. 中文用户名/中文路径下添加视频并完成检测、导出。
2. 随包 ffmpeg 的 scene 检测可用；删除 ffmpeg 后策略禁用并提示。
3. suite 模式：未授权/无授权文件时拒绝进入；有效授权可进入。
4. standalone 包：不校验授权直接进入。
5. PyInstaller 产物：启动主窗口、`--self-check --result-json` 输出 `ok:true`。
6. 批量导出中途取消/模拟卡死时界面响应正常、日志可见。
7. 输出目录不可写、状态目录不可写时界面有明确提示。
8. 长路径/保留设备名视频导出正常，同名输出自动避让。

## 6. 测试数据

自动化测试用 OpenCV 动态生成测试视频（AVI/MJPG），存于 pytest 的临时目录；
额外样例视频位于 `.codex-tmp/audit-noise.avi`、`audit-subtle.avi`，用于人工验证。
