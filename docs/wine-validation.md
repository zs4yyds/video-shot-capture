# Wine 模拟 Windows 验证记录

日期：2026-08-07

在本机 Linux（NixOS）上用 Wine 11.0 模拟 Windows 平台，对
`video-shot-capture` 的 Windows 专属路径做了真实执行验证。

## 环境

- Wine 11.0（`/home/cor/.nix-profile/bin/wine`）
- 虚拟显示：`nix-shell -p xvfb --run 'Xvfb :99 ...'`
- Windows Python 3.11.9（Wine 内安装到 `C:\Python311`）
- Windows wheels：numpy 2.4.6、opencv-python 5.0.0、cryptography 50.0.0
- 下载统一走本机代理 `http://127.0.0.1:7897`

复现脚本：[scripts/wine_validate.sh](../scripts/wine_validate.sh)

## 验证结果

| 项 | 结果 | 说明 |
| --- | --- | --- |
| Windows 注册表机器码 | ✅ | `--machine-code` 返回 `VC-746251E71BB5F4EB173F0BE3`，读取的是 Wine 注册表 `HKLM\SOFTWARE\Microsoft\Cryptography\MachineGuid`（winreg 路径） |
| `--self-check` | ✅ | `ok:true`，OpenCV 5.0.0，输出/状态目录为 Windows 路径（`Z:\tmp\...`），`license_policy=full_access` |
| 中文路径 + 临时副本 | ✅ | `path_needs_temp_copy=True`，实际复制为 ASCII 临时副本（`vsc_*.avi`）；中文文件名视频检测出 2 段（0-3s、3-6s）、抽帧 90x160、导出成功且文件名正确 |
| suite 授权-有效放行 | ✅ | 用测试私钥签发的授权在 Wine 下 `require_authorized` 返回 `VALID True`（签名+机器码+全量放行） |
| suite 授权-缺授权拒绝 | ✅ | 未设置授权文件时抛 `AuthorizationError`（“未收到授权文件路径”），对应 UI-02 拒绝进入 |

## 与真机的差异（重要）

Wine 通过不代表 Windows 真机通过：

- 不是真实 Windows 内核/权限模型：文件 ACL、只读目录真实行为、网络盘挂载仍无法覆盖；
- 未验证 PyInstaller EXE 产物与宿主 VideoCleanLite 联动（需要真机构建+启动）；
- Wine 自身的兼容性问题可能造成误报（Qt/OpenCV 在 Wine 下与真机表现可能不同）；
- 授权私钥为测试用；生产授权体系与工具机器码格式存在不一致（宿主生成器要求 32 位、工具为 VC-24 位），需产品侧统一。

## 结论

Wine 模拟把原先“仅 Windows 实机可验”的注册表机器码、Windows OpenCV/路径、
中文路径临时副本、授权放行/拒绝四条路径变成了**可自动复现的验证**；
但最终发布验收仍建议在 Windows 真机执行 `windows_acceptance.ps1`。
