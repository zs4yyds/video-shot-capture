# 功能点测试截图索引

截图由离屏脚本生成：`scripts/capture_ui_screenshots.py`，输出到 `docs/screenshots/feature/`。
重新生成：

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/capture_ui_screenshots.py
```

截图是**离屏渲染的 Qt 真实界面**，用于功能点存证与人工快速核对；
行为正确性以 [TESTING.md](../../TESTING.md) 的自动化断言为准，截图不做视觉断言。

## 功能点 ↔ 截图映射

覆盖类型说明：
- `状态渲染`：通过真实操作/线程驱动到该状态后渲染；
- `模拟存证`：通过构造状态/猴补丁渲染（不代表真实环境行为，仅外观存证）；
- `外观存证`：仅展示控件外观，真实交互需 Windows 手动；
- `CLI 渲染`：命令行输出文本渲染为图片。

| 功能点 | 截图 | 覆盖类型 | 说明 |
| --- | --- | --- | --- |
| FP-01 主窗口初始布局 | [01-main-window.png](feature/01-main-window.png) | 状态渲染 | 工具栏/队列/中间区/参数面板/日志 |
| FP-02 队列-等待 | [02-queue-waiting.png](feature/02-queue-waiting.png) | 状态渲染 | 添加视频后行状态“等待” |
| FP-03 队列-检测中 | [03-queue-detecting.png](feature/03-queue-detecting.png) | 状态渲染 | 进度 40% + 消息 |
| FP-04 队列-已分段 | [04-queue-detected.png](feature/04-queue-detected.png) | 状态渲染 | 检测完成，首帧条带出现 |
| FP-05 队列-失败 | [05-queue-failed.png](feature/05-queue-failed.png) | 状态渲染 | 失败行 + 错误摘要 |
| FP-06 队列-已取消 | [06-queue-cancelled.png](feature/06-queue-cancelled.png) | 状态渲染 | 取消状态行 |
| FP-07 队列-已过期 | [07-queue-stale.png](feature/07-queue-stale.png) | 状态渲染 | 参数变更后“已过期” |
| FP-08 片段首帧条带 | [08-first-strip.png](feature/08-first-strip.png) | 状态渲染 | 序号+缩略图+时长，横向排列 |
| FP-09 点击片段出候选帧 | [09-candidates.png](feature/09-candidates.png) | 状态渲染 | 候选帧条带生成 |
| FP-10 双击放大预览 | [10-preview-dialog.png](feature/10-preview-dialog.png) | 状态渲染 | 非模态预览窗口 |
| FP-11 勾选后导出可用 | [11-selected-export.png](feature/11-selected-export.png) | 状态渲染 | 首帧/候选帧勾选，导出所选按钮启用 |
| FP-12 参数面板-直方图 | [12-params-histogram.png](feature/12-params-histogram.png) | 状态渲染 | 默认策略/灵敏度/间隔/过滤/格式 |
| FP-13 参数面板-边缘量纲 | [13-params-edge.png](feature/13-params-edge.png) | 状态渲染 | 切换边缘策略后阈值量纲 0-100 |
| FP-14 ffmpeg 缺失警告 | [14-ffmpeg-missing.png](feature/14-ffmpeg-missing.png) | 模拟存证 | 策略禁用 + 警告文案 |
| FP-15 首帧过滤开关 | [15-first-filter.png](feature/15-first-filter.png) | 状态渲染 | 过滤参数组展开 |
| FP-16 导出格式 PNG | [16-format-png.png](feature/16-format-png.png) | 状态渲染 | 格式下拉选中 PNG |
| FP-17 参数预设下拉 | [17-preset-dropdown.png](feature/17-preset-dropdown.png) | 状态渲染 | 预设已保存并在下拉出现 |
| FP-18 导出完成 | [18-export-done.png](feature/18-export-done.png) | 状态渲染 | 真线程导出完成后状态栏/日志含目录 |
| FP-19 导出失败计数 | [19-export-failed.png](feature/19-export-failed.png) | 状态渲染 | 成功 2/失败 1 日志 |
| FP-20 检测取消完成态 | [20-detect-cancelled.png](feature/20-detect-cancelled.png) | 状态渲染 | 取消后进度条复位 + 日志 |
| FP-21 日志可见与换行清洗 | [21-log-visible.png](feature/21-log-visible.png) | 状态渲染 | 回退提示、换行转义 |
| FP-22 设置保存失败提示 | [22-settings-save-failed.png](feature/22-settings-save-failed.png) | 模拟存证 | 界面日志提示 |
| FP-23 日志文件写失败提示 | [23-log-write-failed.png](feature/23-log-write-failed.png) | 模拟存证 | 界面提示 + 不崩溃 |
| FP-24 授权失败弹窗 | [24-auth-failed.png](feature/24-auth-failed.png) | 外观存证 | 模拟弹窗外观；真实拦截需 Windows |
| FP-25 原生文件对话框 | [25-native-file-dialog.png](feature/25-native-file-dialog.png) | 外观存证 | 仅外观；真实选择交互需 Windows |
| FP-26 空态提示 | [26-empty-selection-prompt.png](feature/26-empty-selection-prompt.png) | 外观存证 | “请先选择视频”提示外观 |
| FP-27 自定义输出目录 | [27-custom-output-dir.png](feature/27-custom-output-dir.png) | 状态渲染 | 自定义目录已设置 |
| FP-28 self-check 输出 | [28-self-check.png](feature/28-self-check.png) | CLI 渲染 | ok/opencv/ffmpeg/目录/授权字段 |

## 无法离屏截图的功能点（需 Windows 实机）

以下功能点离屏无法给出有效截图，不列入上表，避免“伪完备”：

- suite 模式真实授权拦截/放行（FP-24 仅为弹窗外观存证）
- standalone EXE 独立启动
- PyInstaller 产物启动与宿主 VideoCleanLite 联动
- 原生文件/文件夹对话框的真实选择交互
- Windows 隐藏/系统文件属性、真实长路径、中文用户名临时副本
- 只读目录的真实权限行为（root 环境绕不过 chmod）

这些项的执行步骤见 [UI_TESTING.md](../../UI_TESTING.md) 第 2 节 A/H 组与第 5 节。
