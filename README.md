# Video Shot Capture

批量把视频按镜头切换自动分段，提取每个片段的代表画面供人工筛选：片段首帧横向排列，选中片段后展示候选帧（默认显示片段内全部帧，也可按间隔抽样），首帧和候选帧可勾选并批量导出为 JPG/PNG。

需求文档见 [REQUIREMENTS.md](REQUIREMENTS.md)，自动化测试矩阵见 [TESTING.md](TESTING.md)，
功能链路 UI 测试用例见 [UI_TESTING.md](UI_TESTING.md)，
测试覆盖一致性审计见 [docs/COVERAGE_AUDIT.md](docs/COVERAGE_AUDIT.md)。

## 本地运行

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
python -m pip install -e .
python -m video_shot_capture.app
```

从 `VideoCleanLite` 套件启动时，工具读取宿主传入的 `VIDEOCLEAN_*` 环境变量；standalone 运行时不校验授权。

### NixOS / Linux（本机开发环境）

项目根目录提供 `shell.nix`，进入开发环境后自带 PySide6、OpenCV、numpy、pytest、cryptography、PySceneDetect、PyAV 和 ffmpeg：

```bash
nix-shell
python -m video_shot_capture.app    # 启动 GUI
python -m pytest tests -q           # 运行测试
```

如果只用无界面环境做测试，可以加 `QT_QPA_PLATFORM=offscreen`。

也可以使用 pip venv 方式，`dev/linux-env.sh` 会自动从 Nix store 补齐 64 位系统库：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[build]"
source dev/linux-env.sh
.venv/bin/python -m pytest tests -q
.venv/bin/python -m video_shot_capture.app
```

无界面环境验证 GUI 可用：

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -c "from PySide6.QtWidgets import QApplication; app=QApplication([]); from video_shot_capture.main_window import MainWindow; w=MainWindow(); print('GUI_OK', w.windowTitle()); w.close(); app.quit()"
```

## Windows 打包

```powershell
.\scripts\build-windows.ps1 -PackageMode suite
.\scripts\build-windows.ps1 -PackageMode standalone
```

默认检测策略为 PySceneDetect 智能转场检测（ContentDetector），按画面内容差异识别真实镜头切换；另提供运动自适应（AdaptiveDetector）、直方图差异、像素/边缘差异、ffmpeg scene 与组合策略。
智能转场检测默认使用 GPU（NVDEC/CUDA）解码，异常时自动降级为 CPU 软解。
ffmpeg scene 检测策略需要随包 ffmpeg；`build-windows.ps1` 会从 PATH 或 `third_party\ffmpeg-win64` 复制 `ffmpeg.exe` 和 `ffprobe.exe` 到包内 `bin` 目录，都没有时自动下载 ffmpeg（含 CUDA/NVDEC 支持），保证打包产物开箱即用。

## 本地一键检查

```bash
./scripts/ci_check.sh
```

依次执行 ruff、pytest 与流程截图完整性校验。

## Windows 实机验收

```powershell
.\scripts\windows_acceptance.ps1 `
  -SuiteExe "D:\dist\VideoShotCapture\VideoShotCapture.exe" `
  -StandaloneExe "D:\dist\VideoShotCapture_standalone\VideoShotCapture.exe" `
  -HostExe "D:\VideoCleanLite\VideoCleanLite.exe" `
  -LicenseFile "D:\licenses\license.json" `
  -TestVideo "D:\测试视频.avi" `
  -SourceRoot "D:\video-shot-capture"
```

脚本自动执行 EXE 自检、授权拦截/放行、standalone 启动、宿主联动与中文路径检查，
传 `-SourceRoot` 时还会在 Windows 真机跑全量 pytest 与 ruff；
结果写入 `.codex-tmp\windows-acceptance\result.json`。

## 同步到宿主 VideoCleanLite

先构建，再同步 manifest 与构建产物（默认目标为同级 `VideoCleanLite/app_extensions/video_shot_capture`）：

```powershell
.\scripts\build-windows.ps1 -PackageMode suite
.\scripts\sync_suite.ps1
```

可用参数：

- `--build-dir <路径>`：指定构建产物目录（默认 `dist\VideoShotCapture`）。
- `--no-copy`：只同步 `tool.json`，不复制构建产物。
- `--force`：目标不在预期的 `app_extensions\video_shot_capture` 下时仍继续。

注意：`sync_suite.ps1` 复制前会删除目标 `VideoShotCapture` 目录，请确保目标位置正确。
