"""Read-only target discovery and patch/localization inspection."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from patcher.agy.discovery import find_agy_binary, resolve_agy_path
from patcher.agy.patcher import get_status as get_agy_status
from patcher.ide.discovery import find_install_root, find_main_js, resolve_target_path
from patcher.ide.patcher import IDE_DONE, IDE_RE, is_already_patched as is_ide_patched
from patcher.manager.discovery import (
    find_asar_relative_to_manager,
    find_manager_binary,
    get_antigravity_version,
    resolve_manager_path,
)
from patcher.manager.patcher import get_status as get_manager_status

LAUNCHER_DIR = Path(__file__).resolve().parent
CONTEXT_VIEWER_DIR = LAUNCHER_DIR / "antigravity-context-viewer"

_NODE_INSPECT_SCRIPT = r"""
const fs = require('fs');
const path = require('path');
const viewerDir = process.argv[1];
const customAsar = process.argv[2] || null;
const stateDir = process.argv[3] || null;

const { findAsarPath, getStateDir, extractFile } = (() => {
  const engine = require(path.join(viewerDir, 'asar-engine'));
  return {
    findAsarPath: engine.findAsarPath,
    getStateDir: engine.getStateDir,
    extractFile: (p, f) => {
      try {
        return engine.builtinAsar.extractFile(p, f);
      } catch {
        return engine.loadAsarEngine().extractFile(p, f);
      }
    }
  };
})();

const { loadModulesConfig, inspectDiskModules } = require(path.join(viewerDir, 'modules-config'));
const { inspectHostRecoveryState } = require(path.join(viewerDir, 'host-recovery'));

const opts = stateDir ? { stateDir } : {};
let asarPath = null;
try {
  asarPath = findAsarPath(customAsar || null);
} catch {
  asarPath = customAsar || null;
}

const cfg = loadModulesConfig(opts);
const disk = inspectDiskModules(asarPath, { ...opts, forceRefresh: true });
const recovery = asarPath
  ? inspectHostRecoveryState({ asarPath, stateDir: stateDir || getStateDir() })
  : { state: 'host_missing', needsRecovery: false, reason: 'asar_not_found', preflight: { blocked: false } };

let hostVersion = null;
let utilsPatched = false;
if (asarPath && fs.existsSync(asarPath)) {
  try {
    hostVersion = JSON.parse(extractFile(asarPath, 'package.json').toString('utf8')).version || null;
  } catch {}
  try {
    const utils = extractFile(asarPath, 'dist/utils.js').toString('utf8');
    utilsPatched = utils.includes('installContextMeter(win)') || utils.includes('installContextMeter');
  } catch {}
}

let meterVersion = null;
try {
  meterVersion = JSON.parse(fs.readFileSync(path.join(viewerDir, 'package.json'), 'utf8')).version || null;
} catch {}

console.log(JSON.stringify({
  ok: true,
  viewerVersion: meterVersion,
  asarFound: Boolean(asarPath && fs.existsSync(asarPath)),
  asarPath: asarPath || null,
  hostVersion,
  asarPatched: utilsPatched,
  meterReady: Boolean(disk && disk.meterReady),
  chineseConfigEnabled: Boolean(cfg && cfg.modules && cfg.modules.chinese && cfg.modules.chinese.enabled && cfg.modules.chinese.language === 'zh-CN'),
  chineseLanguage: (cfg && cfg.modules && cfg.modules.chinese && cfg.modules.chinese.language) || 'en',
  chineseBrandTitle: (cfg && cfg.modules && cfg.modules.chinese && cfg.modules.chinese.brandTitle) || 'english',
  chineseDiskInjected: Boolean(disk && disk.chinese),
  chineseDiskReady: Boolean(disk && disk.chineseReady),
  chineseStatus: (disk && disk.chineseStatus) || 'unknown',
  chineseReason: (disk && disk.chineseReason) || null,
  recoveryState: recovery ? recovery.state : 'unknown',
  needsRecovery: Boolean(recovery && recovery.needsRecovery),
  recoveryReason: recovery ? recovery.reason : null,
  preflightBlocked: Boolean(recovery && recovery.preflight && recovery.preflight.blocked),
  preflightReason: (recovery && recovery.preflight && recovery.preflight.reason) || null,
  preflightGuidance: (recovery && recovery.preflight && recovery.preflight.guidance) || null,
  configCorrupted: Boolean(cfg && cfg.__configCorrupted),
  configError: (cfg && cfg.__configError) || null
}));
"""


@dataclass
class DiscoveredTargets:
    manager_path: str = ""
    asar_path: str = ""
    app_executable: str = ""
    agy_path: str = ""
    ide_main_js: str = ""
    ide_executable: str = ""
    host_version: str = ""


@dataclass
class PatchItemStatus:
    name: str
    found: bool
    path: str
    status: str  # "patched" | "unpatched" | "unknown" | "not_found" | "incomplete"
    detail: str = ""
    required: bool = True

    @property
    def is_ok(self) -> bool:
        if not self.found:
            return not self.required
        return self.status == "patched"


@dataclass
class InspectionReport:
    targets: DiscoveredTargets
    unlock_manager: PatchItemStatus
    unlock_agy: PatchItemStatus
    unlock_ide: PatchItemStatus
    localization: dict[str, Any] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)
    ready_to_launch: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "targets": asdict(self.targets),
            "unlock": {
                "manager": asdict(self.unlock_manager),
                "agy": asdict(self.unlock_agy),
                "ide": asdict(self.unlock_ide),
            },
            "localization": self.localization,
            "issues": self.issues,
            "ready_to_launch": self.ready_to_launch,
        }


def resolve_antigravity_executable(
    manager_path: str = "",
    asar_path: str = "",
) -> str:
    """Resolve the desktop Antigravity executable adjacent to manager/asar."""
    candidates: list[Path] = []
    if asar_path:
        res_dir = Path(asar_path).resolve().parent
        if sys.platform == "win32":
            candidates.extend([res_dir.parent / "Antigravity.exe", res_dir.parent / "antigravity.exe"])
        elif sys.platform == "darwin":
            candidates.append(res_dir.parent / "MacOS" / "Antigravity")
        else:
            candidates.extend([res_dir.parent / "antigravity", res_dir.parent / "Antigravity"])

    if manager_path:
        mgr_dir = Path(manager_path).resolve().parent
        # Usually <root>/resources/bin/language_server.exe -> <root> is 2 levels up
        root_guess = mgr_dir.parent.parent
        if sys.platform == "win32":
            candidates.extend([root_guess / "Antigravity.exe", root_guess / "antigravity.exe"])
        elif sys.platform == "darwin":
            candidates.append(root_guess / "MacOS" / "Antigravity")
        else:
            candidates.extend([root_guess / "antigravity", root_guess / "Antigravity"])

    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return ""


def resolve_ide_executable(main_js_path: str) -> str:
    """Resolve Antigravity IDE executable from resources/app/out/main.js."""
    if not main_js_path:
        return ""
    p = Path(main_js_path).resolve()
    for parent in p.parents:
        if sys.platform == "win32":
            for name in ("Antigravity IDE.exe", "Antigravity.exe"):
                exe = parent / name
                if exe.is_file():
                    return str(exe)
        elif sys.platform == "darwin":
            if parent.name.endswith(".app"):
                exe = parent / "Contents" / "MacOS" / "Antigravity IDE"
                if exe.is_file():
                    return str(exe)
        else:
            for name in ("antigravity-ide", "Antigravity IDE"):
                exe = parent / name
                if exe.is_file():
                    return str(exe)
    return ""


def _is_real_ide_main_js(main_js_path: str) -> bool:
    """Reject unrelated main.js files (e.g., renderer scripts inside repos)."""
    if not main_js_path or not os.path.isfile(main_js_path):
        return False
    try:
        resolved = Path(main_js_path).resolve()
        if resolved == LAUNCHER_DIR or LAUNCHER_DIR in resolved.parents:
            return False
        # Real Electron main.js for Antigravity IDE is large and contains resetIsTierGCPTos()
        with open(resolved, "r", encoding="utf-8", errors="ignore") as f:
            head = f.read()
        if IDE_DONE in head or IDE_RE.search(head):
            return True
        if resolve_ide_executable(str(resolved)):
            return True
    except OSError:
        return False
    return False


def discover_targets(
    custom_app: str = "",
    custom_manager: str = "",
    custom_agy: str = "",
    custom_ide: str = "",
) -> DiscoveredTargets:
    """Locate Antigravity 2.0, CLI (agy), and optional IDE targets."""
    targets = DiscoveredTargets()

    if custom_manager:
        targets.manager_path = resolve_manager_path(custom_manager)
    elif custom_app:
        targets.manager_path = resolve_manager_path(custom_app)
    if not targets.manager_path:
        targets.manager_path = find_manager_binary()

    if custom_app and os.path.isfile(custom_app) and custom_app.lower().endswith(".asar"):
        targets.asar_path = os.path.abspath(custom_app)
    elif custom_app and os.path.isdir(custom_app):
        for rel in (
            os.path.join("resources", "app.asar"),
            os.path.join("Contents", "Resources", "app.asar"),
            "app.asar",
        ):
            cand = os.path.join(os.path.abspath(custom_app), rel)
            if os.path.isfile(cand):
                targets.asar_path = cand
                break

    if not targets.asar_path and targets.manager_path:
        targets.asar_path = find_asar_relative_to_manager(targets.manager_path)

    if targets.manager_path:
        targets.host_version = get_antigravity_version(targets.manager_path) or ""

    targets.app_executable = resolve_antigravity_executable(
        manager_path=targets.manager_path,
        asar_path=targets.asar_path,
    )

    if custom_agy:
        targets.agy_path = resolve_agy_path(custom_agy)
    else:
        targets.agy_path = find_agy_binary()

    if custom_ide:
        resolved = resolve_target_path(custom_ide)
        if resolved and os.path.isdir(resolved):
            resolved = find_main_js(resolved)
        if resolved and os.path.isfile(resolved) and resolved.endswith("main.js"):
            targets.ide_main_js = resolved
    else:
        with contextlib.redirect_stdout(io.StringIO()):
            ide_root = find_install_root()
        if ide_root:
            candidate_js = find_main_js(ide_root)
            if _is_real_ide_main_js(candidate_js):
                targets.ide_main_js = candidate_js

    if targets.ide_main_js:
        targets.ide_executable = resolve_ide_executable(targets.ide_main_js)

    return targets


def inspect_context_viewer_and_i18n(
    asar_path: str = "",
    viewer_dir: Path | None = None,
    state_dir: str = "",
) -> dict[str, Any]:
    """Run Node.js read-only inspection against antigravity-context-viewer."""
    vdir = Path(viewer_dir) if viewer_dir else CONTEXT_VIEWER_DIR
    node_bin = shutil.which("node")
    if not node_bin:
        return {
            "ok": False,
            "error": "未检测到 Node.js 运行时（antigravity-context-viewer 需要 Node.js >= 22.4）",
            "asarFound": bool(asar_path and os.path.isfile(asar_path)),
            "asarPath": asar_path or None,
            "chineseReady": False,
        }
    if not (vdir / "cli.js").is_file():
        return {
            "ok": False,
            "error": f"未找到汉化插件目录: {vdir}",
            "asarFound": bool(asar_path and os.path.isfile(asar_path)),
            "asarPath": asar_path or None,
            "chineseReady": False,
        }

    cmd = [node_bin, "-e", _NODE_INSPECT_SCRIPT, str(vdir), asar_path or "", state_dir or ""]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
        )
    except Exception as exc:
        return {
            "ok": False,
            "error": f"执行 Node.js 状态探测失败: {exc}",
            "asarFound": bool(asar_path and os.path.isfile(asar_path)),
            "asarPath": asar_path or None,
            "chineseReady": False,
        }

    if res.returncode != 0:
        err_msg = (res.stderr or res.stdout or "").strip()
        return {
            "ok": False,
            "error": err_msg or f"Node.js exited with code {res.returncode}",
            "asarFound": bool(asar_path and os.path.isfile(asar_path)),
            "asarPath": asar_path or None,
            "chineseReady": False,
        }

    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("{"):
            try:
                data = json.loads(line)
                data["chineseReady"] = bool(
                    data.get("asarFound")
                    and data.get("meterReady")
                    and data.get("chineseDiskReady")
                    and data.get("chineseConfigEnabled")
                    and not data.get("needsRecovery")
                )
                return data
            except json.JSONDecodeError:
                pass

    return {
        "ok": False,
        "error": f"无法解析状态探测输出: {res.stdout[:300]}",
        "asarFound": bool(asar_path and os.path.isfile(asar_path)),
        "asarPath": asar_path or None,
        "chineseReady": False,
    }


def inspect_all(
    targets: DiscoveredTargets | None = None,
    *,
    viewer_dir: Path | None = None,
    state_dir: str = "",
    require_cli: bool = False,
) -> InspectionReport:
    """Inspect both region-unlock patches and Chinese localization patch."""
    if targets is None:
        targets = discover_targets()

    # 1. Manager (language_server)
    if targets.manager_path and os.path.isfile(targets.manager_path):
        mgr_state, mgr_gate = get_manager_status(targets.manager_path)
        mgr_detail = mgr_gate.desc if mgr_gate else ("signature not found" if mgr_state == "unknown" else "")
        unlock_mgr = PatchItemStatus(
            name="Antigravity 2.0 (language_server)",
            found=True,
            path=targets.manager_path,
            status=mgr_state,
            detail=mgr_detail,
            required=True,
        )
    else:
        unlock_mgr = PatchItemStatus(
            name="Antigravity 2.0 (language_server)",
            found=False,
            path="",
            status="not_found",
            detail="未找到 language_server",
            required=True,
        )

    # 2. CLI (agy)
    if targets.agy_path and os.path.isfile(targets.agy_path):
        agy_state, _ = get_agy_status(targets.agy_path)
        unlock_agy = PatchItemStatus(
            name="Antigravity CLI (agy)",
            found=True,
            path=targets.agy_path,
            status=agy_state,
            detail="eligibility screen off" if agy_state == "patched" else (
                "未应用资格跳过补丁" if agy_state == "unpatched" else "signature not found"
            ),
            required=require_cli,
        )
    else:
        unlock_agy = PatchItemStatus(
            name="Antigravity CLI (agy)",
            found=False,
            path="",
            status="not_found",
            detail="未检测到 agy",
            required=False,
        )

    # 3. Legacy Antigravity IDE (main.js) - optional unless installed
    if targets.ide_main_js and os.path.isfile(targets.ide_main_js):
        try:
            with open(targets.ide_main_js, "r", encoding="utf-8") as f:
                ide_content = f.read()
            ide_patched = is_ide_patched(ide_content)
            unlock_ide = PatchItemStatus(
                name="Antigravity IDE (main.js)",
                found=True,
                path=targets.ide_main_js,
                status="patched" if ide_patched else "unpatched",
                detail="isGoogleInternal -> true" if ide_patched else "未应用 isGoogleInternal 补丁",
                required=False,
            )
        except OSError as exc:
            unlock_ide = PatchItemStatus(
                name="Antigravity IDE (main.js)",
                found=True,
                path=targets.ide_main_js,
                status="unknown",
                detail=f"读取失败: {exc}",
                required=False,
            )
    else:
        unlock_ide = PatchItemStatus(
            name="Antigravity IDE (main.js)",
            found=False,
            path="",
            status="not_found",
            detail="未安装（可选）",
            required=False,
        )

    # 4. Context Viewer & Chinese localization (app.asar + modules.json)
    loc = inspect_context_viewer_and_i18n(
        asar_path=targets.asar_path,
        viewer_dir=viewer_dir,
        state_dir=state_dir,
    )
    if loc.get("asarPath") and not targets.asar_path:
        targets.asar_path = loc["asarPath"]
        if not targets.app_executable:
            targets.app_executable = resolve_antigravity_executable(
                manager_path=targets.manager_path,
                asar_path=targets.asar_path,
            )
    if loc.get("hostVersion") and not targets.host_version:
        targets.host_version = loc["hostVersion"]

    issues: list[str] = []
    if not unlock_mgr.found:
        issues.append("未找到 Antigravity 2.0 (language_server)")
    elif unlock_mgr.status != "patched":
        issues.append(f"Antigravity 2.0 解锁补丁未生效 (状态: {unlock_mgr.status})")

    if unlock_agy.found and unlock_agy.status != "patched":
        issues.append(f"Antigravity CLI (agy) 解锁补丁未生效 (状态: {unlock_agy.status})")
    elif require_cli and not unlock_agy.found:
        issues.append("未找到 Antigravity CLI (agy)")

    if unlock_ide.found and unlock_ide.status != "patched":
        issues.append(f"Antigravity IDE (main.js) 解锁补丁未生效 (状态: {unlock_ide.status})")

    if not loc.get("ok"):
        issues.append(f"汉化/上下文插件检测失败: {loc.get('error', 'unknown')}")
    else:
        if not loc.get("asarFound"):
            issues.append("未找到 Antigravity 宿主 app.asar")
        else:
            if loc.get("needsRecovery"):
                issues.append(f"检测到宿主 app.asar 已被更新或覆盖 (state={loc.get('recoveryState')})")
            if not loc.get("meterReady"):
                issues.append("app.asar 尚未注入 antigravity-context-viewer 主体组件")
            if not loc.get("chineseDiskReady"):
                issues.append(f"app.asar 尚未注入汉化脚本 ({loc.get('chineseReason') or loc.get('chineseStatus')})")
            if not loc.get("chineseConfigEnabled"):
                issues.append("modules.json 中客户端汉化开关未开启 (enabled != true 或 language != zh-CN)")

    if not targets.app_executable:
        issues.append("未找到 Antigravity 桌面端可执行文件")

    ready = len(issues) == 0
    return InspectionReport(
        targets=targets,
        unlock_manager=unlock_mgr,
        unlock_agy=unlock_agy,
        unlock_ide=unlock_ide,
        localization=loc,
        issues=issues,
        ready_to_launch=ready,
    )
