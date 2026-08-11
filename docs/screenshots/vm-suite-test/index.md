# Windows 虚拟机 suite 测试过程截图

测试机：bitbrowser-win（QEMU + SPICE，Windows 10 x64）。

| 步骤 | 截图 | 说明 |
| --- | --- | --- |
| 1 | [01-获取机器码.png](01-获取机器码.png) | 在虚拟机运行 `python -m video_shot_capture.app --machine-code`，得到 `VC-787AA1D2811F651A1CF7C414` |
| 2 | [02-suite构建-内置ffmpeg.png](02-suite构建-内置ffmpeg.png) | `build-windows.ps1 -PackageMode suite`，日志显示 “Using bundled ffmpeg from third_party\ffmpeg-win64” |
| 3 | [03-suite产物确认.png](03-suite产物确认.png) | 确认 `dist\VideoShotCapture\bin\ffmpeg.exe` / `ffprobe.exe` 与 `VideoShotCapture-windows.zip` 存在 |
| 4 | [04-windows-pytest.png](04-windows-pytest.png) | Windows 全量单元/集成测试：116 passed, 3 skipped |
| 5 | [05-ui流程校验.png](05-ui流程校验.png) | Windows 全量 UI 流程校验：81 个场景、0 失败（2 个 spawn 不兼容场景跳过） |
| 6 | [06-授权后suite启动.png](06-授权后suite启动.png) | 本地授权程序生成 license → 设置 `VIDEOCLEAN_LICENSE_FILE` 启动 suite exe → 授权通过，主窗口正常打开 |

授权链路：虚拟机机器码 → `VideoCleanLite/tools/create_license.py`（私钥签名）→ license.json → suite exe 校验通过。
