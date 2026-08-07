# 流程测试场景覆盖矩阵

对应 [UI_TESTING.md](../../../UI_TESTING.md) 的功能链路用例，标注每个用例是否有
离屏流程截图场景（`docs/screenshots/flow/<scenario>/`）。每步截图附带 PASS/FAIL 断言，
结果见各场景 `index.md`。

## UI_TESTING 用例 ↔ 流程场景

| 用例 | 链路 | 流程场景 | 状态 |
| --- | --- | --- | --- |
| UI-01 | suite 有效授权启动 | — | Windows 实机 |
| UI-02 | suite 未授权拒绝 | auth-failed（外观存证）、wine-validation（缺授权拒绝） | Wine ✅，真机复核 |
| UI-03 | standalone 免授权 | — | Windows 实机 |
| UI-04 | 源码/自检 | （CLI 文本截图见 feature/28-self-check.png） | 自动化 |
| UI-05 | 添加单个/多个视频 | main-flow、batch-detect、duplicate-import | ✅ |
| UI-06 | 添加文件夹一层递归 | folder-import | ✅ |
| UI-07 | 移除与清空 | remove-clear | ✅ |
| UI-08 | 检测中禁止移除 | detect-busy-remove | ✅ |
| UI-09 | 行状态展示 | queue-states（六种状态） | ✅ |
| UI-10 | 默认直方图检测 | main-flow | ✅ |
| UI-11 | 策略切换并重检 | strategy-redetect、redetect | ✅ |
| UI-12 | ffmpeg scene | ffmpeg-scene（真实 ffmpeg） | ✅ |
| UI-13 | ffmpeg 缺失禁用 | ffmpeg-missing | ✅ |
| UI-14 | 灵敏度档位与数值 | params-preset | ✅ |
| UI-15 | 最小片段时长 | min-segment | ✅ |
| UI-16 | 首帧过滤与回退 | first-filter-fallback | ✅ |
| UI-17 | 首帧横排展示 | main-flow | ✅ |
| UI-18 | 点击片段出候选帧 | main-flow（QTest 单击） | ✅ |
| UI-19 | 候选帧间隔修改 | interval-change | ✅ |
| UI-20 | 缩略图加载 | main-flow | ✅ |
| UI-21 | 双击放大预览 | preview-flow、candidate-preview | ✅ |
| UI-22 | 勾选与全选 | main-flow、select-all、candidate-select-all | ✅ |
| UI-23 | 切换视频勾选保留 | cross-video | ✅ |
| UI-24 | 导出所选 | main-flow、png-export | ✅ |
| UI-25 | 导出全部首帧 | export-all-first | ✅ |
| UI-26 | 格式切换 PNG | png-export | ✅ |
| UI-27 | 同名避让/同时间戳去重 | dedup-export（含目录列表截图） | ✅ |
| UI-28 | 导出取消 | export-cancel、export-busy-remove | ✅ |
| UI-29 | 导出失败不中断 | export-failed | ✅ |
| UI-30 | 输出目录选择/打开 | custom-output-dir、open-output-dir、open-output-dir-failed | ✅ |
| UI-31 | 参数持久化 | settings-restart | ✅ |
| UI-32 | 预设保存/加载/删除 | params-preset、preset-load-delete | ✅ |
| UI-33 | 结果不跨重启保留 | results-not-persisted | ✅ |
| UI-34 | 日志可见 | main-flow、write-failures、queue-states | ✅ |
| UI-35 | 写失败提示 | write-failures | ✅ |
| UI-36 | 中文路径读写 | chinese-path、wine-validation（临时副本） | ✅（Wine 已验 Windows 临时副本） |
| UI-37 | 长路径与保留设备名 | long-name、reserved-name | ✅ |
| UI-38 | 损坏/网络盘文件 | failure-cancel、batch-partial-failure、read-timeout（读帧超时） | 部分（真实网络盘需 Windows） |
| UI-39 | 只读目录 | write-failures、open-output-dir-failed（模拟） | 部分（真实权限需 Windows） |
| UI-40 | 宿主环境变量 | env-vars（启动→导出→宿主子目录，含 self-check） | ✅ |
| UI-41 | suite EXE 自检 | — | Windows 实机 |
| UI-42 | standalone EXE 启动 | — | Windows 实机 |
| UI-43 | suite 与宿主联动 | — | Windows 实机 |

## 补充场景（超出 43 条用例）

- `duplicate-import`：重复导入去重（3 次添加只入队 1 个）
- `empty-prompts`：空队列点击“检测当前/检测全部/导出所选”的提示行为
- `detect-all-empty`：空队列检测全部提示
- `corrupt-settings-startup`：settings.json 损坏时启动回退默认参数
- `export-busy-remove`：导出中移除被拦截
- `queue-states`：队列六种状态总览
- `env-vars`：宿主环境变量下启动、导出到宿主子目录、self-check 输出
- `read-timeout`：读帧超时报检测失败
- `open-output-dir-failed`：输出目录创建失败提示
- `busy-disables-params`：检测中参数面板禁用、结束后恢复
- `preview-nonmodal`：预览打开时主窗口仍可操作
- `unselect-all`：全选后取消全选，导出按钮重新禁用
- `log-file-content`：日志文件写盘内容与换行清洗
- `combined-strategy`：组合策略检测
- `candidate-thumbnails-all`：候选帧缩略图全部加载
- `export-progress-mid`：导出进度中途状态
- `detect-progress-mid`：检测进度中途状态
- `filter-thresholds`：首帧过滤阈值调节
- `combined-fallback`：组合策略 OpenCV 失败降级 ffmpeg
- `duplicate-stem-videos`：同名视频导出目录按哈希区分
- `preview-switch`：预览窗口切换
- `batch-cancel-mid`：批量检测中途取消，未处理项不误标完成
- `choose-output-dir-cancel`：输出目录对话框取消选择
- `preset-ffmpeg-missing`：加载 ffmpeg 预设但随包缺失时回退直方图
- `export-busy-close`：导出中关闭窗口取消并清理
- `empty-folder-import`：空文件夹导入无异常
- `candidate-isolation`：跨视频切换后候选帧区不残留
- `double-click-detect-busy`：检测中重复点击检测防重入
- `export-stale-prompt`：结果过期后导出提示
- `recover-after-failure`：检测失败后替换视频重检成功
- `progress-after-cancel`：取消导出后进度条归零
- `dedup-ui`：首帧与同时间戳候选只导出一张
- `log-max-lines`：日志行数上限截断
- `short-segment-candidates`：短片段候选区只有首帧
- `clear-busy-flow`：检测中清空被拦截（含提示弹窗）
- `batch-switch-results`：批量检测后切换视频显示各自结果
- `export-dir-auto-create`：多级输出目录不存在时自动创建
- `preset-restart-persist`：预设保存后重启仍在下拉框
- `remove-all-clears-preview`：移除全部视频后中间区清空
- `folder-select-cancel`：添加文件夹对话框取消
- `special-char-name`：特殊字符文件名导出
- `export-again-after-done`：导出完成后可再次导出且文件避让
- `mixed-queue-states`：混合队列同时显示已分段与失败
- `add-order-preserved`：添加顺序与列表顺序一致
- `candidate-selection-across-segments`：跨片段切换后候选勾选保留
- `format-switch-back-jpg`：格式从 PNG 切回 JPG 导出
- `log-file-dated`：日志文件按日期命名
- `export-image-valid`：导出图片可解码且尺寸正确

## 统计

- 流程场景数：83（其中 34 个对应 UI_TESTING 用例，49 个为补充场景）
- 截图总数：274 张，全部为离屏逐步截图（271 个步骤）
- 步骤断言：每个场景步骤带 ✅/❌，当前全部通过
- Windows 实机专属：UI-01/02/03/41/42/43 及 UI-38/39/40 的真实平台行为

重新生成：

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/ui_flow_capture.py
```

完整性校验：

```bash
.venv/bin/python scripts/verify_flow_screenshots.py
```

Windows 实机验收可执行脚本：[windows_acceptance.ps1](../../../scripts/windows_acceptance.ps1)，
覆盖 UI-01/02/03/04/36/41/42/43（`-HostExe` 提供宿主入口时自动执行 UI-43），运行后输出 `result.json`。
