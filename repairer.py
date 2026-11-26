"""Non-interactive patching and localization repair routines."""

from __future__ import annotations

import filecmp
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from inspector import CONTEXT_VIEWER_DIR, InspectionReport
from patcher.agy.patcher import (
    ALL_GATES as AGY_ALL_GATES,
    BAK_EXT as AGY_BAK_EXT,
    _copy_to_user_bin as agy_copy_to_user_bin,
    _mapped as agy_mapped,
    is_locked as is_agy_locked,
)
from patcher.ide.patcher import (
    IDE_DONE,
    IDE_RE,
    _ide_cache_dirs,
    apply_patches as apply_ide_patches,
    is_already_patched as is_ide_patched,
)
from patcher.manager.patcher import (
    BAK_EXT as MGR_BAK_EXT,
    MANAGER_GATE,
    _mapped as mgr_mapped,
    is_locked as is_mgr_locked,
)
from patcher.utils.admin import terminate_processes
from patcher.utils.atomic import apply_patches_to_data, atomic_replace_posix
from patcher.utils.file import (
    ensure_macos_writable,
    file_hash,
    find_app_bundle,
    fix_posix_permissions,
    remove_macos_immutable_flags,
    remove_macos_quarantine,
    resign_macos_binary,
    resign_macos_bundle,
)

ANTIGRAVITY_PROCESS_NAMES = [
    "Antigravity",
    "Antigravity IDE",
    "antigravity",
    "antigravity-ide",
    "language_server",
    "agy",
]


@dataclass
class StepResult:
    target: str
    action: str  # "patched" | "skipped" | "failed" | "configured"
    ok: bool
    message: str


@dataclass
class RepairSummary:
    ok: bool
    steps: list[StepResult] = field(default_factory=list)
    needs_elevation: bool = False
    locked_files: list[str] = field(default_factory=list)


def _create_binary_backup(path: str, bak_ext: str) -> str:
    bak = path + bak_ext
    if os.path.exists(bak):
        if filecmp.cmp(path, bak, shallow=False):
            return bak
    if sys.platform == "darwin":
        ensure_macos_writable(path)
    shutil.copy2(path, bak)
    fix_posix_permissions(bak)
    return bak


def _write_binary_patched(path: str, patches: list[tuple[int, Any]]) -> None:
    if os.name == "nt":
        with open(path, "r+b") as f:
            bdata = bytearray(f.read())
            bdata = apply_patches_to_data(bdata, patches)
            f.seek(0)
            f.write(bdata)
            f.flush()
            os.fsync(f.fileno())
    else:
        with open(path, "rb") as f:
            bdata = bytearray(f.read())
        bdata = apply_patches_to_data(bdata, patches)
        if sys.platform == "darwin":
            ensure_macos_writable(path)
        atomic_replace_posix(path, bytes(bdata))

    resign_macos_bundle(path)
    resign_macos_binary(path)


def patch_manager_binary(path: str) -> StepResult:
    """Apply region-unlock patch to language_server binary without interactive prompts."""
    if not path or not os.path.isfile(path):
        return StepResult("Antigravity 2.0 (language_server)", "skipped", False, "目标文件不存在")

    if is_mgr_locked(path):
        return StepResult("Antigravity 2.0 (language_server)", "failed", False, f"文件被占用: {path}")

    try:
        with mgr_mapped(path) as data:
            kind, off, matched_gate = MANAGER_GATE.resolve(data)
    except LookupError as exc:
        return StepResult("Antigravity 2.0 (language_server)", "failed", False, f"特征码未匹配: {exc}")
    except OSError as exc:
        return StepResult("Antigravity 2.0 (language_server)", "failed", False, f"读取失败: {exc}")

    if kind == "patched":
        return StepResult("Antigravity 2.0 (language_server)", "skipped", True, "已打补丁")

    try:
        _create_binary_backup(path, MGR_BAK_EXT)
        _write_binary_patched(path, [(off, matched_gate)])
        return StepResult(
            "Antigravity 2.0 (language_server)",
            "patched",
            True,
            f"已应用 {matched_gate.desc} @ 0x{off:x}",
        )
    except PermissionError as exc:
        return StepResult("Antigravity 2.0 (language_server)", "failed", False, f"权限不足: {exc}")
    except Exception as exc:
        return StepResult("Antigravity 2.0 (language_server)", "failed", False, f"写入失败: {exc}")


def patch_agy_binary(path: str) -> StepResult:
    """Apply eligibility-unlock patch to agy CLI binary without interactive prompts."""
    if not path or not os.path.isfile(path):
        return StepResult("Antigravity CLI (agy)", "skipped", True, "未安装，已跳过")

    if is_agy_locked(path):
        return StepResult("Antigravity CLI (agy)", "failed", False, f"文件被占用: {path}")

    patches: list[tuple[int, Any]] = []
    try:
        with agy_mapped(path) as data:
            all_patched = True
            for gate_obj, gate_label in AGY_ALL_GATES:
                matches = gate_obj.resolve_all(data)
                for kind, offsets, concrete_gate in matches:
                    if kind == "unpatched":
                        all_patched = False
                        for off in offsets:
                            patches.append((off, concrete_gate))
            if all_patched:
                return StepResult("Antigravity CLI (agy)", "skipped", True, "已打补丁")
    except LookupError as exc:
        return StepResult("Antigravity CLI (agy)", "failed", False, f"特征码未匹配: {exc}")
    except OSError as exc:
        return StepResult("Antigravity CLI (agy)", "failed", False, f"读取失败: {exc}")

    try:
        _create_binary_backup(path, AGY_BAK_EXT)
        _write_binary_patched(path, patches)
        if os.name == "posix":
            agy_copy_to_user_bin(path)
        return StepResult(
            "Antigravity CLI (agy)",
            "patched",
            True,
            f"已修补 {len(patches)} 处 Gate",
        )
    except PermissionError as exc:
        return StepResult("Antigravity CLI (agy)", "failed", False, f"权限不足: {exc}")
    except Exception as exc:
        return StepResult("Antigravity CLI (agy)", "failed", False, f"写入失败: {exc}")


def patch_ide_main_js(main_js_path: str) -> StepResult:
    """Apply isGoogleInternal patch to Antigravity IDE main.js without prompts."""
    if not main_js_path or not os.path.isfile(main_js_path):
        return StepResult("Antigravity IDE (main.js)", "skipped", True, "未安装，已跳过")

    try:
        with open(main_js_path, "r", encoding="utf-8") as f:
            content = f.read()
    except OSError as exc:
        return StepResult("Antigravity IDE (main.js)", "failed", False, f"读取失败: {exc}")

    if is_ide_patched(content):
        return StepResult("Antigravity IDE (main.js)", "skipped", True, "已打补丁")

    new_content, results = apply_ide_patches(content)
    applied = any(r.get("Applied") for r in results)
    if not applied or new_content == content:
        return StepResult("Antigravity IDE (main.js)", "failed", False, "未找到 isGoogleInternal 匹配模式")

    backup_path = main_js_path + ".bak"
    try:
        if sys.platform == "darwin":
            app_path = find_app_bundle(main_js_path)
            if app_path:
                remove_macos_immutable_flags(app_path)
                remove_macos_quarantine(app_path)
        if not os.path.exists(backup_path):
            shutil.copy2(main_js_path, backup_path)
            fix_posix_permissions(backup_path)
        with open(main_js_path, "w", encoding="utf-8") as f:
            f.write(new_content)
        fix_posix_permissions(main_js_path)
    except PermissionError as exc:
        return StepResult("Antigravity IDE (main.js)", "failed", False, f"权限不足或文件被占用: {exc}")
    except Exception as exc:
        return StepResult("Antigravity IDE (main.js)", "failed", False, f"写入失败: {exc}")

    for cdir in _ide_cache_dirs():
        if os.path.isdir(cdir):
            shutil.rmtree(cdir, ignore_errors=True)
    resign_macos_bundle(main_js_path)
    return StepResult("Antigravity IDE (main.js)", "patched", True, "已应用 isGoogleInternal -> true")


def enable_chinese_config_only(
    viewer_dir: Path | None = None,
    state_dir: str = "",
) -> StepResult:
    """Update modules.json to enable Chinese localization without repacking app.asar."""
    vdir = Path(viewer_dir) if viewer_dir else CONTEXT_VIEWER_DIR
    node_bin = shutil.which("node")
    if not node_bin:
        return StepResult("汉化配置 (modules.json)", "failed", False, "未检测到 Node.js")

    script = r"""
const path = require('path');
const viewerDir = process.argv[1];
const stateDir = process.argv[2] || null;
const { loadModulesConfig, saveModulesConfig } = require(path.join(viewerDir, 'modules-config'));
const opts = stateDir ? { stateDir } : {};
const cfg = loadModulesConfig(opts);
cfg.modules.chinese.enabled = true;
cfg.modules.chinese.language = 'zh-CN';
cfg.modules.chinese.lastUpdated = new Date().toISOString();
saveModulesConfig(cfg, opts);
console.log(JSON.stringify({ ok: true, enabled: cfg.modules.chinese.enabled, language: cfg.modules.chinese.language }));
"""
    res = subprocess.run(
        [node_bin, "-e", script, str(vdir), state_dir or ""],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    if res.returncode != 0:
        msg = (res.stderr or res.stdout or "").strip()
        return StepResult("汉化配置 (modules.json)", "failed", False, msg or "配置写入失败")
    return StepResult("汉化配置 (modules.json)", "configured", True, "已开启简体中文 (zh-CN)")


def patch_context_viewer_and_i18n(
    asar_path: str,
    viewer_dir: Path | None = None,
    state_dir: str = "",
) -> StepResult:
    """Install/repair antigravity-context-viewer + Chinese localization into app.asar."""
    vdir = Path(viewer_dir) if viewer_dir else CONTEXT_VIEWER_DIR
    node_bin = shutil.which("node")
    if not node_bin:
        return StepResult("汉化补丁 (app.asar)", "failed", False, "未检测到 Node.js")

    cli_js = vdir / "cli.js"
    if not cli_js.is_file():
        return StepResult("汉化补丁 (app.asar)", "failed", False, f"未找到 {cli_js}")

    cmd = [node_bin, str(cli_js), "install", "--enable-chinese", "--disk-only"]
    if asar_path:
        cmd.extend(["--path", asar_path])

    env = os.environ.copy()
    if state_dir:
        env["AG_METER_STATE_DIR"] = state_dir

    res = subprocess.run(
        cmd,
        cwd=str(vdir),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if res.returncode != 0:
        combined = "\n".join(x for x in (res.stderr, res.stdout) if x).strip()
        return StepResult("汉化补丁 (app.asar)", "failed", False, combined or f"退出码 {res.returncode}")

    return StepResult("汉化补丁 (app.asar)", "patched", True, "已注入 ContextMeter 与简体中文汉化")


def find_locked_targets(report: InspectionReport) -> list[str]:
    """Return paths of target binaries currently locked by running processes (Windows)."""
    locked: list[str] = []
    if report.unlock_manager.found and report.unlock_manager.status == "unpatched":
        if is_mgr_locked(report.unlock_manager.path):
            locked.append(report.unlock_manager.path)
    if report.unlock_agy.found and report.unlock_agy.status == "unpatched":
        if is_agy_locked(report.unlock_agy.path):
            locked.append(report.unlock_agy.path)
    return locked


def close_running_antigravity(wait_seconds: float = 1.5) -> bool:
    """Terminate running Antigravity processes so locked binaries/asar can be patched."""
    ok = terminate_processes(ANTIGRAVITY_PROCESS_NAMES)
    if ok:
        time.sleep(wait_seconds)
    return ok


def apply_missing_patches(
    report: InspectionReport,
    *,
    viewer_dir: Path | None = None,
    state_dir: str = "",
) -> RepairSummary:
    """Apply any missing unlock patches and Chinese localization patches."""
    steps: list[StepResult] = []
    needs_elevation = False
    locked = find_locked_targets(report)

    # 1. Manager unlock patch
    if report.unlock_manager.found and report.unlock_manager.status != "patched":
        res = patch_manager_binary(report.unlock_manager.path)
        steps.append(res)
        if not res.ok and "权限不足" in res.message:
            needs_elevation = True
    elif report.unlock_manager.found:
        steps.append(StepResult("Antigravity 2.0 (language_server)", "skipped", True, "已打补丁"))

    # 2. CLI (agy) unlock patch
    if report.unlock_agy.found and report.unlock_agy.status != "patched":
        res = patch_agy_binary(report.unlock_agy.path)
        steps.append(res)
        if not res.ok and "权限不足" in res.message:
            needs_elevation = True
    elif report.unlock_agy.found:
        steps.append(StepResult("Antigravity CLI (agy)", "skipped", True, "已打补丁"))

    # 3. IDE (main.js) unlock patch (optional)
    if report.unlock_ide.found and report.unlock_ide.status != "patched":
        res = patch_ide_main_js(report.unlock_ide.path)
        steps.append(res)
        if not res.ok and "权限不足" in res.message:
            needs_elevation = True

    # 4. Chinese localization + context-viewer
    loc = report.localization
    if not loc.get("ok"):
        steps.append(StepResult("汉化补丁 (app.asar)", "failed", False, loc.get("error", "探测失败")))
    elif not loc.get("asarFound"):
        steps.append(StepResult("汉化补丁 (app.asar)", "failed", False, "未找到 app.asar"))
    else:
        need_asar_patch = bool(
            loc.get("needsRecovery")
            or not loc.get("meterReady")
            or not loc.get("chineseDiskReady")
        )
        need_config_only = not need_asar_patch and not loc.get("chineseConfigEnabled")

        if need_asar_patch:
            res = patch_context_viewer_and_i18n(
                asar_path=report.targets.asar_path or loc.get("asarPath") or "",
                viewer_dir=viewer_dir,
                state_dir=state_dir,
            )
            steps.append(res)
            if not res.ok and ("EPERM" in res.message or "EBUSY" in res.message or "权限" in res.message):
                if "EBUSY" in res.message or "锁定" in res.message:
                    locked.append(report.targets.asar_path or "app.asar")
                else:
                    needs_elevation = True
        elif need_config_only:
            steps.append(enable_chinese_config_only(viewer_dir=viewer_dir, state_dir=state_dir))
        else:
            steps.append(StepResult("汉化补丁 (app.asar)", "skipped", True, "已注入并开启简体中文"))

    overall_ok = all(s.ok for s in steps)
    return RepairSummary(
        ok=overall_ok,
        steps=steps,
        needs_elevation=needs_elevation,
        locked_files=list(dict.fromkeys(locked)),
    )
