# Antigravity Launcher（补丁 + 汉化校验启动器）

一个轻量级的 **Antigravity 启动前校验与自动修补启动器**。在每次启动 Antigravity 客户端之前，自动检验本地是否已正确应用**地区/资格解锁补丁**与**简体中文汉化补丁**；若发现客户端自动更新导致补丁失效或配置被重置，自动按需修补并二次复检通过后再拉起主程序。

---

## 核心特性

- **启动前双检（纯只读）**：
  1. **解锁补丁检验**（基于 [AvenCores/open-antigravity-patcher](https://github.com/AvenCores/open-antigravity-patcher)）：
     - Antigravity 2.0 后端 `language_server`（`hasValidAuth=true` 机器码特征检验）
     - Antigravity CLI `agy`（Eligibility Check 机器码特征检验）
     - 兼容检查旧版 Antigravity IDE `main.js`（`isGoogleInternal -> true`，自动过滤无关 JS 文件）
  2. **汉化与上下文查看器检验**（基于 [elviscjn-cjn/antigravity-context-viewer](https://github.com/elviscjn-cjn/antigravity-context-viewer)）：
     - 检验 `app.asar` 中 `ContextMeter` 组件与汉化脚本（`preload.js` + `i18n`）是否完整注入
     - 检验 `modules.json` 中 `chinese.enabled === true` 且 `language === "zh-CN"`
     - 检验宿主是否因官方更新而覆盖了 `app.asar`（`needsRecovery`）
- **零侵入快速启动**：所有补丁与汉化均就绪时，**不修改任何磁盘文件、不请求提权**，直接以普通用户权限启动 `Antigravity.exe`。
- **智能按需修复**：
  - 若仅 `modules.json` 汉化开关关闭，仅更新配置，不重打包 `app.asar`；
  - 若二进制或 `app.asar` 被官方更新覆盖，自动创建 `.agybak` / `.bak` 备份并重新注入；
  - 若遇到系统安装目录无写权限（Windows），仅对修补子进程触发一次 UAC 提权，修补结束后仍以**普通用户权限**启动客户端，避免 IDE 继承管理员权限。
- **防裸奔保护**：修补后自动执行二次复检，未通过复检时阻止启动，避免在无补丁状态下连接服务端。

---

## 工作流程

```text
启动 launcher.py / launch.bat
   │
   ├─► 1. 自动探测 Antigravity 2.0 (language_server / app.asar) 与 agy CLI
   ├─► 2. 只读检验解锁补丁 + 汉化注入 + modules.json 开关
   │
   ├─[全部就绪]──────────────────────────────────────────► 4. 直接以普通权限启动 Antigravity
   │
   └─[存在缺失/被更新覆盖]
         │
         ├─► 3. 备份原文件 -> 按需重打解锁补丁 & 重注汉化补丁 -> 二次复检
         │        (文件被占用时支持 --kill-running；无写权限时仅修补子进程提权)
         └─[复检通过]────────────────────────────────────► 4. 启动 Antigravity
```

---

## 环境要求

- **操作系统**：Windows 10/11（主要支持，含一键 `.bat` 与桌面快捷方式脚本），亦兼容 macOS / Linux 核心命令行逻辑
- **Python**：3.10+（需安装 `packaging`）
- **Node.js**：22.4+（用于 `antigravity-context-viewer` 的 ASAR 检验与注入）
- **Git**（如使用 submodule 方式拉取上游汉化组件）

---

## 快速开始

### 1. 克隆仓库（含 Submodule）

```bash
git clone --recursive https://github.com/Clocker711/antigravity-launcher.git
cd antigravity-launcher
```

> 如果克隆时忘记加 `--recursive`，可补执行：
> ```bash
> git submodule update --init --recursive
> ```

### 2. 安装 Python 依赖

```bash
pip install -r requirements.txt
```

### 3. 运行测试与只读自检

```bash
# 运行单元测试（仅使用隔离临时目录，不触碰本机客户端）
python -m unittest discover -s tests -v

# 仅检验当前本机 Antigravity 补丁与汉化状态（不修改文件、不启动）
python launcher.py --check-only
```

### 4. 日常启动与桌面快捷方式（Windows）

- **直接启动**：双击 [launch.bat](launch.bat) 或运行：
  ```bash
  python launcher.py --auto-fix
  ```
- **创建桌面快捷方式**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\create_shortcut.ps1
  ```
  会在桌面生成带有 Antigravity 图标的 `Antigravity (补丁校验启动).lnk`。

---

## 命令行参数

| 参数 | 说明 |
|---|---|
| `--check-only` | 仅检验补丁与汉化状态并退出（`0`=全部就绪，`2`=存在缺失），不修改也不启动 |
| `--no-launch` | 检验并按需修补完成后不启动 Antigravity |
| `-y`, `--auto-fix` | 检测到补丁或汉化缺失时自动修补，无需交互确认 |
| `--kill-running` | 目标文件被运行中的 Antigravity 进程锁定时，自动关闭进程后重试 |
| `--cdp-port <PORT>` | 启动 Antigravity 时附加 `--remote-debugging-port=<PORT>` |
| `--require-cli` | 将 `agy` CLI 也纳入强制就绪项（未安装或未打补丁则阻止启动） |
| `--app-path <PATH>` | 手动指定 Antigravity 安装目录或 `app.asar` 路径 |
| `--manager-path <PATH>` | 手动指定 `language_server` 路径 |
| `--agy-path <PATH>` | 手动指定 `agy` CLI 路径 |
| `--ide-path <PATH>` | 手动指定旧版 Antigravity IDE 路径 |
| `--json` | 以 JSON 格式输出结构化检测与启动报告 |
| `-- <args...>` | 透传额外参数给 Antigravity 主程序（如工作区路径） |

---

## 项目结构

```text
antigravity-launcher/
├── launcher.py                   # 主启动器 CLI 入口（双检 -> 修补 -> 复检 -> 启动）
├── inspector.py                  # 只读探测与补丁/汉化状态校验模块
├── repairer.py                   # 非交互式补丁应用与汉化修复模块
├── launch.bat                    # Windows 一键启动批处理（ASCII + CRLF）
├── create_shortcut.ps1           # Windows 桌面快捷方式生成脚本
├── patcher/                      # 地区/资格解锁补丁引擎（源自 open-antigravity-patcher）
├── antigravity-context-viewer/   # Git Submodule（源自 elviscjn-cjn/antigravity-context-viewer）
├── tests/                        # 隔离单元测试
├── requirements.txt              # Python 依赖
└── LICENSE                       # GPL-3.0 开源协议
```

---

## 上游致谢与开源协议

- 地区与资格解锁补丁核心模块源自 [AvenCores/open-antigravity-patcher](https://github.com/AvenCores/open-antigravity-patcher)（**GPL-3.0**）
- 简体中文汉化与上下文面板组件源自 [elviscjn-cjn/antigravity-context-viewer](https://github.com/elviscjn-cjn/antigravity-context-viewer)（**MIT**）
- 本启动器项目整体采用 **GPL-3.0** 协议发布，详见 [LICENSE](LICENSE)。

---

## 风险提示与免责声明

1. **服务端校验限制**：本启动器仅用于确保本地客户端补丁与汉化补丁不因更新而丢失，**无法绕过 Google 服务端的账号地区、订阅许可（`403 SUBSCRIPTION_REQUIRED`）、IP 封锁（`400`）或配额限制（`429`）**。
2. **版本兼容与安全提示**：二进制特征码与 ASAR 注入依赖特定客户端版本结构。官方客户端大版本更新后，若特征码不再匹配，启动器会安全中止修补并保留原有备份（`.agybak` / `.bak`）。
3. **合规风险**：修改官方客户端文件违反相应产品服务条款，可能触发数字签名失效提示或账号风控，请自行评估并承担使用风险。本项目仅供学习与本地环境自动化研究使用。
