"""Antigravity Launcher: pre-flight check for unlock + Chinese localization patches before launching."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from inspector import DiscoveredTargets, InspectionReport, discover_targets, inspect_all
from patcher.constants import (
    COLOR_BOLD,
    COLOR_CYAN,
    COLOR_DIM,
    COLOR_GREEN,
    COLOR_RED,
    COLOR_YELLOW,
)
from patcher.utils.admin import is_admin
from patcher.utils.console import color, err, hint, info, ok, setup_console, warn
from repairer import (
    RepairSummary,
    apply_missing_patches,
    close_running_antigravity,
)

LAUNCHER_VERSION = "1.0.0"


def _status_badge(status: str, found: bool, required: bool) -> str:
    if not found:
        return color("MISSING", COLOR_RED, COLOR_BOLD) if required else color("NOT INSTALLED", COLOR_DIM)
    if status == "patched":
        return color("OK (PATCHED)", COLOR_GREEN, COLOR_BOLD)
    if status == "unpatched":
        return color("NEED PATCH", COLOR_YELLOW, COLOR_BOLD)
    return color(status.upper(), COLOR_RED, COLOR_BOLD)


def print_report(report: InspectionReport) -> None:
    print()
    print(color("  ╔══════════════════════════════════════════════════════════════╗", COLOR_CYAN, COLOR_BOLD))
    print(color(f"  ║  Antigravity 启动前补丁 & 汉化校验器  v{LAUNCHER_VERSION:<22}║", COLOR_CYAN, COLOR_BOLD))
    print(color("  ╚══════════════════════════════════════════════════════════════╝", COLOR_CYAN, COLOR_BOLD))
    print()

    t = report.targets
    ver = t.host_version or "unknown"
    info(f"目标程序: {color(t.app_executable or '未找到', COLOR_CYAN)} (v{ver})")
    print()

    print(color("  [1] 地区 / 资格解锁补丁 (AvenCores/open-antigravity-patcher)", COLOR_BOLD))
    for item in (report.unlock_manager, report.unlock_agy, report.unlock_ide):
        badge = _status_badge(item.status, item.found, item.required)
        detail = f" — {item.detail}" if item.detail else ""
        print(f"      • {item.name:<34} {badge}{color(detail, COLOR_DIM)}")
        if item.found and item.path:
            print(f"        {color(item.path, COLOR_DIM)}")

    print()
    print(color("  [2] 汉化 & 上下文查看器 (elviscjn-cjn/antigravity-context-viewer)", COLOR_BOLD))
    loc = report.localization
    if not loc.get("ok"):
        print(f"      • 探测状态                           {color('ERROR', COLOR_RED, COLOR_BOLD)} — {loc.get('error')}")
    else:
        asar_badge = color("FOUND", COLOR_GREEN, COLOR_BOLD) if loc.get("asarFound") else color("MISSING", COLOR_RED, COLOR_BOLD)
        meter_badge = color("OK", COLOR_GREEN, COLOR_BOLD) if loc.get("meterReady") else color("NEED PATCH", COLOR_YELLOW, COLOR_BOLD)
        zh_disk_badge = color("OK", COLOR_GREEN, COLOR_BOLD) if loc.get("chineseDiskReady") else color("NEED PATCH", COLOR_YELLOW, COLOR_BOLD)
        zh_cfg_badge = color("ENABLED (zh-CN)", COLOR_GREEN, COLOR_BOLD) if loc.get("chineseConfigEnabled") else color("DISABLED", COLOR_YELLOW, COLOR_BOLD)
        rec_badge = color("NEED RECOVERY", COLOR_YELLOW, COLOR_BOLD) if loc.get("needsRecovery") else color("HEALTHY", COLOR_GREEN, COLOR_BOLD)

        print(f"      • 宿主 app.asar                     {asar_badge}")
        if loc.get("asarPath"):
            print(f"        {color(loc['asarPath'], COLOR_DIM)}")
        print(f"      • ContextMeter 主体注入             {meter_badge}")
        print(f"      • 汉化脚本磁盘注入 (preload/i18n)   {zh_disk_badge}")
        print(f"      • 汉化配置开关 (modules.json)       {zh_cfg_badge}")
        print(f"      • 宿主更新/覆盖检测                 {rec_badge}")

    print()
    if report.ready_to_launch:
        ok("所有解锁补丁与汉化补丁均已就绪，可以直接启动 Antigravity。")
    else:
        warn("检测到以下待处理项：")
        for issue in report.issues:
            print(f"      - {color(issue, COLOR_YELLOW)}")
    print()


def print_repair_summary(summary: RepairSummary) -> None:
    print()
    info("修补执行结果：")
    for s in summary.steps:
        if s.ok:
            badge = color(s.action.upper(), COLOR_GREEN, COLOR_BOLD)
        else:
            badge = color("FAILED", COLOR_RED, COLOR_BOLD)
        print(f"      • {s.target:<34} {badge} — {s.message}")
    print()


def _prompt_yes_no(question: str, default_yes: bool = True) -> bool:
    if not sys.stdin or not sys.stdin.isatty():
        return default_yes
    suffix = "Y/n" if default_yes else "y/N"
    try:
        ans = input(color(f"  [?] {question} ({suffix}): ", COLOR_CYAN, COLOR_BOLD)).strip().lower()
    except EOFError:
        return default_yes
    if not ans:
        return default_yes
    return ans in ("y", "yes", "是", "1")


def _run_elevated_repair_windows(args: argparse.Namespace) -> int:
    """Invoke a UAC-elevated --no-launch --auto-fix pass and wait for completion."""
    if os.name != "nt" or is_admin():
        return 1

    script_path = os.path.abspath(__file__)
    repair_args = [script_path, "--auto-fix", "--no-launch"]
    if args.kill_running:
        repair_args.append("--kill-running")
    if args.app_path:
        repair_args.extend(["--app-path", args.app_path])
    if args.manager_path:
        repair_args.extend(["--manager-path", args.manager_path])
    if args.agy_path:
        repair_args.extend(["--agy-path", args.agy_path])

    params = subprocess.list2cmdline(repair_args)
    ps_cmd = (
        f"$p = Start-Process -FilePath '{sys.executable}' "
        f"-ArgumentList '{params.replace(chr(39), chr(39)*2)}' "
        f"-Verb RunAs -Wait -PassThru; exit $p.ExitCode"
    )
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=False)
    return res.returncode


def launch_antigravity(
    executable_path: str,
    extra_args: list[str] | None = None,
    cdp_port: int | None = None,
) -> int:
    """Launch Antigravity detached as the current (non-elevated) user."""
    if not executable_path or not os.path.isfile(executable_path):
        raise FileNotFoundError(f"找不到 Antigravity 可执行文件: {executable_path}")

    cmd = [executable_path]
    if cdp_port:
        cmd.append(f"--remote-debugging-port={cdp_port}")
    if extra_args:
        cmd.extend(extra_args)

    if os.name == "nt" and not extra_args and not cdp_port:
        os.startfile(executable_path)
        return 0

    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        kwargs["creationflags"] = detached | new_group
    else:
        kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **kwargs)
    return proc.pid


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Antigravity 启动器：启动前自动检验解锁补丁与汉化补丁",
    )
    parser.add_argument("--check-only", action="store_true", help="仅检验补丁与汉化状态，不修补也不启动")
    parser.add_argument("--no-launch", action="store_true", help="检验并按需修补后不启动 Antigravity")
    parser.add_argument("-y", "--auto-fix", action="store_true", help="检测到补丁或汉化缺失时自动修补，不询问")
    parser.add_argument("--kill-running", action="store_true", help="若文件被运行中的 Antigravity 占用，自动关闭后再修补")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出检验结果")
    parser.add_argument("--require-cli", action="store_true", help="强制要求检测到 agy CLI 且已打补丁")
    parser.add_argument("--cdp-port", type=int, default=None, help="启动时附加 --remote-debugging-port=<PORT>")
    parser.add_argument("--app-path", default="", help="手动指定 Antigravity 安装目录或 app.asar 路径")
    parser.add_argument("--manager-path", default="", help="手动指定 language_server 路径")
    parser.add_argument("--agy-path", default="", help="手动指定 agy CLI 路径")
    parser.add_argument("--ide-path", default="", help="手动指定旧版 Antigravity IDE main.js 或根目录")
    parser.add_argument("--state-dir", default="", help="指定 antigravity-context-viewer 状态目录")
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = argv if argv is not None else sys.argv[1:]
    if "--json" in raw_argv:
        if hasattr(sys.stdout, "reconfigure"):
            try:
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    else:
        setup_console()
    parser = build_arg_parser()
    args, passthrough = parser.parse_known_args(argv)
    if passthrough and passthrough[0] == "--":
        passthrough = passthrough[1:]

    targets: DiscoveredTargets = discover_targets(
        custom_app=args.app_path,
        custom_manager=args.manager_path,
        custom_agy=args.agy_path,
        custom_ide=args.ide_path,
    )

    report = inspect_all(
        targets,
        state_dir=args.state_dir,
        require_cli=args.require_cli,
    )

    if args.json and args.check_only:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0 if report.ready_to_launch else 2

    if not args.json:
        print_report(report)

    if args.check_only:
        return 0 if report.ready_to_launch else 2

    # 需要修补
    if not report.ready_to_launch:
        do_fix = args.auto_fix or _prompt_yes_no("检测到补丁或汉化未就绪，是否立即自动修补后再启动？", default_yes=True)
        if not do_fix:
            warn("用户取消修补，已中止启动。")
            return 1

        summary = apply_missing_patches(report, state_dir=args.state_dir)
        if not args.json:
            print_repair_summary(summary)

        # 若因文件被运行中进程锁定导致失败，尝试关闭进程后重试一次
        if not summary.ok and summary.locked_files:
            should_kill = args.kill_running or _prompt_yes_no(
                "部分目标文件被运行中的 Antigravity 占用，是否关闭相关进程并重试修补？",
                default_yes=False,
            )
            if should_kill:
                info("正在关闭运行中的 Antigravity 进程...")
                close_running_antigravity()
                report = inspect_all(targets, state_dir=args.state_dir, require_cli=args.require_cli)
                summary = apply_missing_patches(report, state_dir=args.state_dir)
                if not args.json:
                    print_repair_summary(summary)

        # 若因权限不足失败且在 Windows 非管理员环境，仅以管理员权限执行修补（不以管理员权限启动 IDE）
        if not summary.ok and summary.needs_elevation and os.name == "nt" and not is_admin():
            info("写入安装目录需要管理员权限，正在请求 UAC 提权执行修补（修补后仍将以普通权限启动客户端）...")
            elev_rc = _run_elevated_repair_windows(args)
            if elev_rc == 0:
                summary = RepairSummary(ok=True, steps=summary.steps)
            else:
                err(f"提权修补失败 (退出码: {elev_rc})")

        # 修补后复检
        report = inspect_all(targets, state_dir=args.state_dir, require_cli=args.require_cli)
        if not report.ready_to_launch:
            if args.json:
                print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
            else:
                err("修补后复检仍未通过，已阻止启动以防止未打补丁运行：")
                for issue in report.issues:
                    print(f"      - {color(issue, COLOR_RED)}")
            return 1

        if not args.json:
            ok("复检通过！所有补丁与汉化均已就绪。")

    if args.no_launch:
        if args.json:
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        else:
            info("已指定 --no-launch，校验完成后退出。")
        return 0

    exe = report.targets.app_executable or report.targets.ide_executable
    if not exe:
        err("未找到可启动的 Antigravity 可执行文件。")
        return 1

    if os.name == "nt" and is_admin():
        warn("当前启动器正以管理员权限运行；建议平时以普通用户权限启动，避免 IDE 继承管理员权限。")

    pid = launch_antigravity(exe, extra_args=passthrough, cdp_port=args.cdp_port)
    if args.json:
        out = report.to_dict()
        out["launched"] = {"executable": exe, "pid": pid, "cdpPort": args.cdp_port}
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        ok(f"已启动 Antigravity ({f'PID: {pid}' if pid else 'ShellExecute'}): {color(exe, COLOR_CYAN)}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n  [i] 已取消。")
        raise SystemExit(130)
