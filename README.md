# Video Shot Capture

批量把视频按镜头切换自动分段，提取每个片段的代表画面供人工筛选：片段首帧横向排列，选中片段后展示候选帧（默认每 2 秒一帧），首帧和候选帧可勾选并批量导出为 JPG/PNG。

需求文档见 [REQUIREMENTS.md](REQUIREMENTS.md)。

## 本地运行

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
python -m pip install -e .
python -m video_shot_capture.app
```

从 `VideoCleanLite` 套件启动时，工具读取宿主传入的 `VIDEOCLEAN_*` 环境变量；standalone 运行时不校验授权。

## Windows 打包

```powershell
.\scripts\build-windows.ps1 -PackageMode suite
.\scripts\build-windows.ps1 -PackageMode standalone
```

ffmpeg scene 检测策略需要随包 ffmpeg；`build-windows.ps1` 会尝试从 PATH 复制 `ffmpeg.exe` 和 `ffprobe.exe` 到包内 `bin` 目录，找不到时该策略在界面中禁用。
