from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import sys
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

PRODUCT_ID = "VideoCleanLite"
LICENSE_VERSION = 1
MAX_LICENSE_BYTES = 256 * 1024
PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAvXuSKQAj141HHb9iizimh/XGwh02MZq4GVqonqgkg3g=
-----END PUBLIC KEY-----
"""

TRUTHY_VALUES = {"1", "true", "yes", "y", "on"}
SUITE_FEATURES = {"*", "all", "suite", "videoclean_lite", PRODUCT_ID.lower()}


class AuthorizationError(RuntimeError):
    pass


@dataclass(frozen=True)
class AuthorizationStatus:
    valid: bool
    message: str
    machine_code: str
    license_path: Path | None = None
    holder: str = ""
    skipped: bool = False
    payload: dict[str, Any] | None = None


def require_authorized(
    tool_id: str,
    app_name: str = "工具",
    *,
    required: bool | None = None,
    strict_features: bool | None = None,
    show_message: bool = True,
) -> AuthorizationStatus:
    status = check_authorization(tool_id, required=required, strict_features=strict_features)
    if status.valid:
        return status
    if show_message:
        show_authorization_error(app_name, status)
    raise AuthorizationError(status.message)


def check_authorization(
    tool_id: str,
    *,
    required: bool | None = None,
    strict_features: bool | None = None,
) -> AuthorizationStatus:
    machine_code = current_machine_code()
    if not authorization_required(required):
        return AuthorizationStatus(True, "当前运行模式未启用工具授权校验", machine_code, skipped=True)

    license_path = installed_license_path()
    if license_path is None:
        return AuthorizationStatus(
            False,
            "未收到 VideoCleanLite 授权文件路径。请从已授权的 VideoCleanLite 工具包启动本工具。",
            machine_code,
        )
    if not license_path.exists():
        return AuthorizationStatus(False, f"授权文件不存在：{license_path}", machine_code, license_path=license_path)

    try:
        payload = load_license_payload(license_path)
        verify_license_payload(payload, machine_code)
        if not license_allows_tool(payload, tool_id, strict_features_enabled(strict_features)):
            raise AuthorizationError(f"当前授权未开通工具：{tool_id}")
    except Exception as exc:
        return AuthorizationStatus(False, str(exc), machine_code, license_path=license_path)

    holder = str(payload.get("holder") or "")
    return AuthorizationStatus(
        True,
        "授权有效",
        machine_code,
        license_path=license_path,
        holder=holder,
        payload=payload,
    )


def authorization_required(required: bool | None = None) -> bool:
    if required is not None:
        return bool(required)
    return env_truthy("VIDEO_SHOT_CAPTURE_AUTH_REQUIRED") or env_truthy("VIDEOCLEAN_TOOL_AUTH_REQUIRED")


def strict_features_enabled(strict_features: bool | None = None) -> bool:
    if strict_features is not None:
        return bool(strict_features)
    return env_truthy("VIDEO_SHOT_CAPTURE_AUTH_STRICT_FEATURES") or env_truthy("VIDEOCLEAN_TOOL_AUTH_STRICT_FEATURES")


def env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in TRUTHY_VALUES


def installed_license_path() -> Path | None:
    env_path = os.environ.get("VIDEOCLEAN_LICENSE_FILE", "").strip()
    if not env_path:
        return None
    return Path(env_path).expanduser().resolve()


def load_license_payload(path: Path) -> dict[str, Any]:
    try:
        if path.stat().st_size > MAX_LICENSE_BYTES:
            raise AuthorizationError(f"授权文件过大（> {MAX_LICENSE_BYTES} 字节）")
    except OSError as exc:
        raise AuthorizationError(f"无法读取授权文件：{exc}") from exc
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise AuthorizationError(f"授权文件不是有效 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise AuthorizationError("授权文件格式错误：根对象必须是 JSON 对象")
    return payload


def verify_license_payload(payload: dict[str, Any], machine_code: str) -> None:
    if payload.get("product") != PRODUCT_ID:
        raise AuthorizationError("授权文件不属于 VideoCleanLite")
    try:
        version = int(payload.get("version", 0))
    except (TypeError, ValueError) as exc:
        raise AuthorizationError("授权文件版本格式错误") from exc
    if version != LICENSE_VERSION:
        raise AuthorizationError("授权文件版本不受支持")

    signature_text = str(payload.get("signature") or "")
    if not signature_text:
        raise AuthorizationError("授权文件缺少签名")
    try:
        signature = base64.b64decode(signature_text.encode("ascii"), validate=True)
    except Exception as exc:
        raise AuthorizationError(f"授权签名格式错误：{exc}") from exc

    try:
        public_key().verify(signature, canonical_license_payload(payload))
    except Exception as exc:
        raise AuthorizationError("授权签名无效，文件可能被篡改或不是由当前私钥生成") from exc

    try:
        licensed_code = normalize_machine_code(str(payload.get("machine_code") or ""))
        local_codes = current_machine_codes()
    except AuthorizationError as exc:
        raise AuthorizationError(f"授权文件机器码格式错误：{exc}") from exc
    if licensed_code not in local_codes:
        raise AuthorizationError("授权文件绑定的机器码与当前电脑不一致")

    if not bool(payload.get("permanent")):
        expires_at = str(payload.get("expires_at") or "")
        if not expires_at:
            raise AuthorizationError("非永久授权缺少到期日期")
        try:
            expires_on = date.fromisoformat(expires_at)
        except ValueError as exc:
            raise AuthorizationError("授权到期日期格式错误，应为 YYYY-MM-DD") from exc
        if expires_on < date.today():
            raise AuthorizationError(f"授权已于 {expires_at} 过期")


def public_key() -> Any:
    try:
        from cryptography.hazmat.primitives import serialization
    except ImportError as exc:
        raise AuthorizationError("缺少授权校验依赖 cryptography") from exc
    return serialization.load_pem_public_key(PUBLIC_KEY_PEM)


def canonical_license_payload(payload: dict[str, Any]) -> bytes:
    signed_payload = {key: value for key, value in payload.items() if key != "signature"}
    return json.dumps(signed_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def license_allows_tool(payload: dict[str, Any], tool_id: str, strict: bool) -> bool:
    # 产品决策（2026-08-07）：授权为全量放行，一份有效授权可开启全部工具，
    # 不做按工具白名单限制。strict 仅作为预留机制，默认关闭，需要时由
    # VIDEO_SHOT_CAPTURE_AUTH_STRICT_FEATURES / VIDEOCLEAN_TOOL_AUTH_STRICT_FEATURES
    # 或 require_authorized(strict_features=True) 显式开启。
    features = payload.get("features", payload.get("tools", payload.get("enabled_tools")))
    if features is None:
        return not strict
    if isinstance(features, str):
        feature_values = {features.strip().lower()}
    elif isinstance(features, list):
        feature_values = {str(item).strip().lower() for item in features}
    else:
        return False
    feature_values.discard("")
    normalized_tool_id = tool_id.strip().lower()
    return normalized_tool_id in feature_values or bool(feature_values & SUITE_FEATURES)


def _read_windows_machine_guid() -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg

        key_path = r"SOFTWARE\Microsoft\Cryptography"
        flags = getattr(winreg, "KEY_WOW64_64KEY", 0)
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_READ | flags)
        except OSError:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_READ)
        with key:
            value, _kind = winreg.QueryValueEx(key, "MachineGuid")
        return str(value).strip()
    except Exception:
        return ""


def _fallback_identifier() -> str:
    mac = uuid.getnode()
    parts = [
        f"node={platform.node().strip().lower()}",
        f"system={platform.system().strip().lower()}",
        f"machine={platform.machine().strip().lower()}",
        f"mac={mac:012x}",
    ]
    return "|".join(parts)


def current_machine_code() -> str:
    guid = _read_windows_machine_guid()
    source = f"machine-guid={guid.lower()}" if guid else _fallback_identifier()
    digest = hashlib.sha256(f"{PRODUCT_ID}|machine-code-v1|{source}".encode()).hexdigest().upper()
    compact = digest[:32]
    groups = [compact[index : index + 4] for index in range(0, len(compact), 4)]
    return "VCL-" + "-".join(groups)


def legacy_machine_code() -> str:
    """旧版机器码（VC- + 24 位十六进制），用于兼容历史授权文件。"""
    guid = _read_windows_machine_guid()
    raw = guid.encode("utf-8") if guid else _fallback_identifier().encode("utf-8")
    return "VC-" + hashlib.sha256(raw).hexdigest()[:24].upper()


def current_machine_codes() -> set[str]:
    """本机全部有效机器码（新旧两代），授权文件绑定任一即可通过校验。"""
    return {normalize_machine_code(current_machine_code()), normalize_machine_code(legacy_machine_code())}


def normalize_machine_code(value: str) -> str:
    text = str(value or "").strip().upper()
    if text.startswith("VCL-"):
        compact = "".join(
            ch
            for ch in text
            if ("0" <= ch <= "9") or ("A" <= ch <= "Z")
        )
        compact = compact[3:]
        if len(compact) != 32:
            raise AuthorizationError("机器码格式错误：VCL- 后应为 32 位字母数字")
        groups = [compact[index : index + 4] for index in range(0, len(compact), 4)]
        return "VCL-" + "-".join(groups)
    if text.startswith("VC-"):
        compact = text[3:]
        if len(compact) != 24 or any(ch not in "0123456789ABCDEF" for ch in compact):
            raise AuthorizationError("机器码格式错误：VC- 后应为 24 位十六进制")
        return "VC-" + compact
    raise AuthorizationError("机器码格式错误：必须以 VC- 或 VCL- 开头")


def show_authorization_error(app_name: str, status: AuthorizationStatus) -> None:
    try:
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox()
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(f"{app_name} - 授权校验失败")
        box.setText("当前授权无法使用此工具。")
        box.setDetailedText(f"机器码：{status.machine_code}\n\n{status.message}")
        box.exec()
    except Exception:
        print(f"授权校验失败：{status.message}", file=sys.stderr, flush=True)
