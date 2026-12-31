# TabBridge

把 Android 平板/手机当作电脑的**外接键盘鼠标 + 剪贴板 + 音频输出 + 存储挂载**，通过 ADB 直连，**不传视频、不镜像屏幕**。

> Control an Android tablet over ADB as an external keyboard/mouse target (UHID), with clipboard sync, audio forwarding, FUSE storage mount, USB reverse tethering and a Tauri system-tray desktop client.

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.9%2B-3776ab.svg)](https://www.python.org/)
[![Tauri](https://img.shields.io/badge/desktop-Tauri%202-24c8db.svg)](https://tauri.app/)
[![Platform](https://img.shields.io/badge/platform-Linux-lightgrey.svg)](#系统要求)

---

## 特性

- **真正的虚拟键鼠**：通过 ADB 把输入事件发给平板上的 `scrcpy-server`，由 Android 的 UHID 创建真实的虚拟鼠标和键盘（Android 12+，无需 root）
- **不传视频**：平板显示自己的界面，延迟低、几乎不占带宽；电脑上只跑一个轻量的控制通道
- **随时切换控制权**：键盘切换键（默认 `KEY_INSERT`）、鼠标侧键（默认前进侧键）、可选显示器边缘穿越（KDE Wayland + XWayland）
- **自动纳管全部键鼠**：自动接管所有物理鼠标/键盘和 RustDesk 远程虚拟键鼠，支持热插拔（inotify + 后台线程），断开的设备自动移除、重新插上自动加回
- **剪贴板双向同步**：只同步纯文本；文件/图片/URI 列表自动忽略
- **音频转发**：把 Android 媒体声音以原始 PCM 送到电脑扬声器（PipeWire / PulseAudio / ALSA / ffplay）
- **存储挂载**：通过 ADB + FUSE 把平板 `/sdcard` 挂到 `~/tablet`
- **USB 网络共享**：内置 [Gnirehtet](https://github.com/Genymobile/gnirehtet)，通过 `adb reverse` + Android `VpnService` 把电脑的网络反向共享给平板（所有 App 可用）
- **自动优先 USB**：自动模式下有 USB 设备优先 USB（更稳、无 Wi-Fi 抖动）；运行中插入 USB 自动切换，拔线自动回退无线
- **无线调试友好**：扫码配对（二维码）、配对码配对（IP/端口自动发现）、mDNS 自动发现（原始 mDNS / avahi / adb 兜底）、无线端口变化自动重连
- **可靠的连接管理**：主动检测控制连接断开、退避自动重连、无线链路质量监测、系统桌面通知
- **图形客户端**：Tauri 2 + Vue 3 的系统托盘客户端，带**分步配置向导**、状态总览、连接管理、场景预设、浅色/深色主题
- **全局持久日志**：托盘、桥接、API、UI 操作统一写入轮转日志文件，便于事后排查
- **只依赖 Python 标准库**（核心），图形客户端为 Rust + WebKitGTK

---

## 系统要求

- **电脑**：Linux（需要 evdev、Wayland/XWayland），Python 3.9+，`adb`（`sudo apt install adb`）
- **平板**：Android 12+（UHID 需要；音频转发需要 Android 11+），建议开启无线调试或使用 USB 数据线
- **权限**：当前用户需在 `input` 组（`id -nG` 中应有 `input`），否则无法读取/独占 `/dev/input/event*`
- **可选**：
  - 挂载存储：`python3-fuse`、`fuse3`
  - 剪贴板：`wl-clipboard`（Wayland）、`xclip`（X11）或 KDE Klipper
  - 音频：`pipewire-bin`（`pw-play`）、`pulseaudio-utils`（`pacat`/`paplay`）、`alsa-utils`（`aplay`）或 `ffplay`
  - 边缘穿越：`xrandr`（XWayland 可用）
  - 桌面通知：`libnotify-bin`（`notify-send`）
- **图形客户端运行库**：`libwebkit2gtk-4.1-0`、`libgtk-3-0`、`libayatana-appindicator3-1`

---

## 安装

### 方式一：直接运行源码

```bash
git clone https://github.com/4YStudio/tabbridge.git
cd tabbridge

# 可选：安装为命令（用户级）
python3 -m pip install --user --break-system-packages --no-deps --no-build-isolation .

# 或者不安装，直接用 python3 -m tabbridge
python3 -m tabbridge --help
```

### 方式二：构建并安装 `.deb`

`.deb` 会同时打包 Python 核心和 Tauri 托盘客户端 `tabbridge-tray`、桌面菜单入口与图标。

```bash
# 构建托盘客户端（首次需要；需要 Rust/Cargo、Node.js + pnpm、webkit2gtk-4.1 / gtk3 / libappindicator 开发包）
scripts/build_tray.sh

# 打包并安装
scripts/build_deb.sh
sudo apt install ./dist/tabbridge_<version>_amd64.deb
# 卸载：sudo apt remove tabbridge
```

`scripts/build_deb.sh` 会在托盘二进制缺失或源码更新时自动调用 `scripts/build_tray.sh`。

### 从源码构建托盘客户端的依赖（Debian/Ubuntu/KDE）

```bash
sudo apt install cargo nodejs pnpm libwebkit2gtk-4.1-dev libgtk-3-dev \
    libayatana-appindicator3-dev librsvg2-dev
```

---

## 快速开始

### 托盘图形界面（推荐）

```bash
tabbridge tray        # 等价于直接运行 tabbridge-tray
```

- 启动后桥接作为子进程在后台运行并常驻系统托盘，**关掉终端或关闭窗口都不会停止**
- 首次使用会显示「状态总览」，点「运行配置向导」按 3 步完成：**连接设备 → 使用场景 → 确认启动**
- 托盘图标颜色表示状态：灰=已停止、琥珀=正在启动/自动重连、绿=电脑模式、蓝=平板模式、红=出错
- 关闭窗口只是隐藏到托盘；退出请用托盘菜单「退出 TabBridge」或窗口内「停止桥接」
- 连接页可管理 USB/无线设备、配对、扫码、切换设备、开启「自动优先使用 USB 有线」
- 功能页可开关剪贴板/音频/挂载/USB 网络共享，切换页可调切换键、侧键、鼠标速度、鼠标上报频率、边缘穿越
- 设置窗口底部可勾选「登录桌面时自动启动托盘」

### 命令行交互向导

```bash
tabbridge             # 在终端里直接运行 = 进入中文向导
tabbridge wizard      # 同上（别名 tabbridge start）
```

非交互环境（脚本/systemd）不带参数运行会自动回退到 `run --audio --mount`。

### 直接启动

```bash
# 日常全套：键鼠 + 剪贴板 + 音频 + 挂载 ~/tablet
tabbridge run --audio --mount

# 只跑键鼠 + 剪贴板
tabbridge run

# 指定无线设备
tabbridge run --serial 192.168.1.20:37001

# 启用 USB 网络共享（平板通过电脑上网）
tabbridge run --tether --mount
```

---

## 连接平板

### USB 有线（最稳、低延迟）

1. 用支持数据传输的 USB 线连接平板
2. 平板打开 **开发者选项 → USB 调试**，并在弹窗中允许本机调试
3. 连接页「USB 有线连接」会出现 `使用 USB 有线：<序列号>` 按钮，点击即可设为默认设备；或直接 `tabbridge run --serial <序列号>`

> 如果 `adb devices` 没列出 USB 设备，但系统能看到 USB ADB 接口，连接页会提示并给出「重新识别 USB（重启 ADB 服务）」按钮。

### 无线调试（Android 11+）

**扫码配对（推荐）**：连接页 →「扫码配对（二维码）」，平板打开 **设置 → 开发者选项 → 无线调试 → 使用二维码配对设备** 扫描电脑上的二维码（`WIFI:T:ADB;S:studio-…;P:…;;`，有效期 3 分钟），自动完成 `adb pair` 并 `adb connect`。

**配对码配对**：平板打开「使用配对码配对设备」弹窗并保持打开，电脑端打开「无线调试配对（6 位配对码）」弹窗，IP 和端口会自动发现，只需输入 6 位配对码；配对成功后自动发现连接端口并连接。

**连接已配对设备**：连接页「连接已配对的无线设备」填 `IP:端口`（或从 mDNS 发现列表选），也可以只填 IP 让 mDNS 自动找端口。

**从 USB 切换到无线**：USB 连着平板时点击「USB 切到无线」，自动读取平板 Wi-Fi IP 并执行 `adb tcpip 5555`。

> Linux 上 `adb mdns services` 经常返回空，TabBridge 内置原始 mDNS 查询 + `avahi-browse` + `adb mdns services` 三层发现，能拿到服务实例、端口和机型名。

### 自动优先 USB 与无线回退

- 默认开启「自动优先使用 USB 有线」：设备留空（自动）时，只要有 USB ADB 设备就优先用 USB
- 桥接运行在无线时插入 USB，托盘会每 2 秒检查并在 1~2 秒内自动切到 USB 并重启桥接
- 拔掉 USB 后，自动重连会回退到上次记住的无线地址（`state.json` 中的 `wireless_serial`，含 mDNS 端口变化查找）
- 可在连接页关闭此开关，按指定设备运行

---

## 功能详解

### 键鼠桥接

启动后处于 **host 模式**（电脑模式）：键鼠正常控制电脑，程序只被动观察切换键/侧键。

触发切换后进入 **tablet 模式**：用 `EVIOCGRAB` 独占所有候选键鼠，电脑光标停止响应，键鼠事件经 HID 报告发给平板的虚拟 UHID 键鼠；再按一次切换键回到电脑模式。

- **切换键**：默认 `KEY_INSERT`，按下并松开时切换，切换键本身不会发送给平板
- **鼠标侧键**：默认前进侧键（`BTN_EXTRA`），可改 `back` / `both` / `none`
- **边缘穿越**：可选，电脑模式下鼠标移到指定 XWayland 显示器边缘继续向外推即进入平板模式
- **鼠标上报频率**：默认 125Hz 合并上报（按键/滚轮仍立即发送），可调 60/125/250/500Hz 或原始模式
- **鼠标速度倍率**：`--mouse-scale`（默认 1.0）

### 剪贴板同步

默认开启，只同步**纯文本**：

- 电脑 → 平板：轮询 `wl-paste` / Klipper D-Bus / `xclip`，变化时发送 `TYPE_SET_CLIPBOARD`
- 平板 → 电脑：scrcpy server 以 `clipboard_autosync=true` 运行，变化时发 `TYPE_CLIPBOARD`
- 出现 `text/uri-list`、`x-special/*`、`*-copied-files` 等文件/图片类型时跳过，不会把文件 URI 列表当文本同步
- 不会把剪贴板内容打印到日志

### 音频转发

`--audio` 时以 `audio=true audio_codec=raw audio_source=output` 启动 scrcpy-server，平板用 AudioRecord 捕获 48 kHz 立体声 s16le PCM，通过独立音频 socket 直接写入 `pw-play`（或 `pacat`/`paplay`/`aplay`/`ffplay`）。

- `--audio-latency-ms`（默认 50，可试 30~40）、`--audio-volume`（软件增益）、`--audio-target`（指定输出设备）
- 转发期间平板自身扬声器静音（`audio_source=output`）；DRM 保护内容/通话可能没有声音

### 存储挂载

`--mount` 通过 FUSE 把平板 `/sdcard` 挂到 `~/tablet`（`--mountpoint` 可改）：

- 读文件走 `adb exec-out cat`；写文件先缓存本地，关闭时 `adb push` 到临时名再 `mv` 覆盖
- 目录元数据用 `stat` 批量读取并缓存约 10 秒
- 依赖 `python3-fuse` 与 `fuse3`；退出/停止桥接时自动卸载

### USB 网络共享（Gnirehtet）

功能页开启「USB 网络共享」后（命令行 `--tether`），桥接会运行内置的 [Gnirehtet](https://github.com/Genymobile/gnirehtet)：

- PC 端启动 relay server，平板端通过内置 APK 的 Android `VpnService` 建虚拟网卡 `tun0`，流量经 `adb reverse` 回到 PC 再出网
- 平板所有 App（包括不认系统代理的 App、TCP/UDP）都能用电脑网络
- 首次启用自动把 `gnirehtet.apk`（约 24KB）安装到平板
- 停止桥接/退出/自动重连时自动停止 relay 并执行 `gnirehtet stop` 清理平板 VPN

### 自动重连、通知与诊断

- **主动掉线检测**：读线程 EOF、发送失败、scrcpy-server 退出都会被记录，主循环每 ≤0.5s 检查，电脑模式下也能 1 秒内发现断线
- **自动重连**：断开后按 0.8s → 1.5s → 3s → 5s → 8s → 12s → 16s → 20s 退避重试最多 8 次，重连时自动选择设备（优先 USB）并用 mDNS 找无线新端口；手动「停止」会取消重连
- **桌面通知**（`notify-send`，窗口隐藏/最小化时）：启动成功、进入平板模式、回到电脑模式、连接断开、重连成功、重连失败
- **无线链路监测**：无线 ADB 时每秒 ping 平板，最近 20 次出现 >120ms 尖峰或丢包时输出警告并在界面提示；停止时输出统计
- **诊断日志**：出现异常时输出 `[诊断]` 行（输入事件排队延迟、事件循环阻塞、处理耗时、控制通道发送阻塞、热插拔扫描耗时、剪贴板读取耗时、单次批量事件等）

### 全局持久日志

所有组件统一写入：

```
~/.local/state/tabbridge/logs/tabbridge.log
```

- 每行格式：`2026-01-01 12:00:00.123 [pid] [来源] 内容`，来源包括 `[rust]` `[bridge]` `[cli]` `[api]` `[ui]` `[notify]`
- 单文件 2MB 自动轮转，保留 `tabbridge.log.1` … `.5`
- 界面「日志」页可查看实时日志、载入历史日志尾部、复制路径、打开日志目录
- 命令行：`tabbridge log -n 200` 或 `tabbridge log --path`

---

## 命令参考

| 命令 | 说明 |
| --- | --- |
| `tabbridge` / `tabbridge wizard` | 终端交互式启动向导 |
| `tabbridge tray`（别名 `gui`） | 启动 Tauri 托盘客户端（等价于 `tabbridge-tray`） |
| `tabbridge run [选项]` | 启动键鼠桥接（最常用） |
| `tabbridge pair` | 无线调试配对并连接（配对码） |
| `tabbridge connect [IP:端口]` | 连接已配对无线地址并保存 |
| `tabbridge wifi` | 通过 USB 执行 `adb tcpip` 切到无线 |
| `tabbridge mount` | 单独挂载平板 `/sdcard`（前台） |
| `tabbridge devices` | 列出输入设备、候选键鼠与 XWayland 显示器 |
| `tabbridge doctor` | 检查 adb/输入/剪贴板/音频/FUSE 环境 |
| `tabbridge selftest` | 协议编码自检（无需平板） |
| `tabbridge log [-n N] [--path]` | 查看全局日志 |

### `tabbridge run` 常用选项

| 选项 | 默认 | 说明 |
| --- | --- | --- |
| `-s, --serial` | 自动 | ADB 序列号或 `IP:端口` |
| `--connect IP:端口` | – | 先执行 `adb connect` |
| `--adb PATH` | `PATH` 中的 adb | 指定 adb 可执行文件 |
| `--mouse` / `--keyboard` | 全部候选 | 只接管指定 evdev 路径或设备名（可多次） |
| `--toggle-key` | `KEY_INSERT` | 键盘切换键（Linux 按键名） |
| `--toggle-mouse-button` | `forward` | 鼠标侧键切换：`forward`/`back`/`both`/`none` |
| `--mouse-hz` | `125` | 鼠标移动合并上报频率，`0`=不合并 |
| `--mouse-scale` | `1.0` | 鼠标位移倍率 |
| `--edge-monitor NAME` | – | 边缘穿越显示器（XWayland） |
| `--edge-side` | `right` | 触发边缘：`right`/`left`/`top`/`bottom` |
| `--no-clipboard` | 开启 | 关闭剪贴板同步 |
| `--clipboard-backend` | `auto` | `auto`/`wl`/`klipper`/`xclip` |
| `--clipboard-interval` | `0.4` | 电脑剪贴板轮询间隔（秒） |
| `--audio` | 关 | 转发平板声音到电脑 |
| `--audio-latency-ms` | `50` | 音频缓冲延迟（毫秒） |
| `--audio-volume` | `1.0` | 音频软件增益 |
| `--audio-target SINK` | 系统默认 | 指定输出设备（`pactl list short sinks`） |
| `--tether` | 关 | USB 网络共享（Gnirehtet） |
| `--mount` | 关 | 同时挂载 `/sdcard` |
| `--mountpoint` | `~/tablet` | 挂载目录 |
| `--android-path` | `/sdcard` | 要挂载的 Android 目录 |
| `-v, --verbose` | 关 | 输出 scrcpy-server 详细日志 |

---

## 配置与状态文件

| 路径 | 内容 |
| --- | --- |
| `~/.local/state/tabbridge/state.json`（`$XDG_STATE_HOME`） | 默认设备 serial、`wireless_serial`、`prefer_usb`、键鼠设备名（诊断用）、向导/界面配置 `wizard_profile`、`verbose` |
| `~/.local/state/tabbridge/logs/tabbridge.log*` | 全局持久日志（2MB × 5 轮转） |
| `~/.local/state/tabbridge/qr_session.json` | 扫码配对会话（一次性，用完即删，权限 0600） |
| `~/.config/autostart/tabbridge-tray.desktop` | 界面里勾选“登录桌面时自动启动托盘”后生成 |

环境变量：`ADB`（adb 路径）、`TABBRIDGE_PYTHON` / `TABBRIDGE_PY_ROOT`（托盘调用 Python 核心）、`TABBRIDGE_LOG_DIR`（日志目录）、`TABBRIDGE_NO_LOG_FILE=1`（关闭文件日志）、`TABBRIDGE_ADB_LIBUSB=0`（不自动切换 libusb adb 后端）。

---

## 工作原理

```
┌──────────────────────── PC ────────────────────────┐        ┌──────── Android 平板 ────────┐
│  Tauri 托盘 (Rust)                                  │        │                              │
│   ├─ 托盘图标/菜单、自动重连、USB 优先、桌面通知      │        │                              │
│   └─ 启动/停止桥接子进程 ──► python -m tabbridge run │        │                              │
│                                                      │  ADB   │                              │
│  输入线程 (evdev + EVIOCGRAB) ── UHID_INPUT ──► 控制 socket ──► scrcpy-server (control)     │
│  剪贴板线程 ── TYPE_SET_CLIPBOARD ─────────────►   │  forward│   ├─ UHID 虚拟键盘/鼠标       │
│  音频线程 ◄── raw PCM 音频 socket ◄──────────────  │        │   └─ 剪贴板 / 音量键输出       │
│  FUSE 挂载子进程 ── adb exec-out/push ──────────►  │        │                              │
│  Gnirehtet relay ◄── adb reverse + VpnService ────┼────────►│  VpnService (tun0)            │
└────────────────────────────────────────────────────┘        └──────────────────────────────┘
```

- 内置 `tabbridge/data/scrcpy-server`（基于 scrcpy 5.1 的 server 模块构建，不传视频，仅控制通道）
- 通过控制 socket 发送 `TYPE_UHID_CREATE` 创建虚拟键盘和鼠标（HID 报告描述符与 scrcpy 一致）
- 平板端 `/dev/uhid` 创建真实 HID 设备，Android 显示鼠标指针、支持中文输入法
- 键鼠事件按 `SYN_REPORT` 合并，映射为 USB HID usage 后经 UHID 发送
- 鼠标移动按 `--mouse-hz` 合并，按键/滚轮立即发送；热插拔用 inotify + 后台线程打开/分类/延迟 close，不阻塞输入主循环
- 启动时会检测 adb 服务后端：若为旧 USB 轮询后端（`device poll` 约每 1.2 秒唤醒 USB 控制器造成周期性卡顿）会自动 `adb kill-server` 并以 `ADB_LIBUSB=1` 重启为 libusb 热插拔后端
- 鼠标离开平板模式时并行解除所有设备的 `EVIOCGRAB`

### 项目结构

```
tabbridge/                 Python 核心（仅标准库）
├── cli.py                 命令行入口与交互向导
├── daemon.py              输入事件主循环（host/tablet 模式、热插拔、诊断）
├── adb.py                 ADB/scrcpy-server 控制连接、libusb 后端切换
├── protocol.py            scrcpy 控制协议 + UHID 报告编码
├── evdev.py / inputs.py   纯 Python evdev 读取、设备枚举与抓取
├── keymap.py              Linux 键码 → USB HID usage
├── clipboard.py           剪贴板双向同步（wl / klipper / xclip）
├── audio.py               音频转发（raw PCM → pw-play 等）
├── adbstorage.py          ADB + FUSE 存储挂载
├── cursor.py              X11 光标/边缘穿越
├── mdns.py                mDNS 服务发现（原始查询 / avahi / adb）
├── api.py                 供图形客户端调用的 JSON API
├── tether.py              Gnirehtet USB 网络共享管理
├── linkmon.py             无线链路质量监测
├── logging_setup.py       全局持久日志
├── profile.py             配置项默认值与校验
└── data/                  内置 scrcpy-server、Gnirehtet、图标
desktop/                   Tauri 2 + Vue 3 托盘客户端
├── src/                   前端界面（Vue 3 + motion-v + lucide）
└── src-tauri/             Rust 壳（托盘、桥接进程管理、自动重连、通知、日志）
scripts/                   构建脚本（build_tray.sh / build_deb.sh / build_server.sh / gen_icons.py）
tests/                     unittest 测试（100+ 用例）
contrib/                   桌面入口文件
```

---

## 常见问题与排查

- **先看日志**：`tabbridge log -n 200`，或界面「日志」页 → 打开日志目录；日志包含托盘/桥接/API/UI 完整时间线
- **卡顿**：先看日志是否有 `[诊断]` 行（PC 侧事件循环/排队延迟）或「无线 ADB 链路质量差」警告
  - USB 卡顿：检查是否有 `[诊断] 输入事件排队延迟`（内核/USB 层）或 `事件循环阻塞`；确认 adb 已切到 libusb 后端（日志会提示）
  - 无线卡顿：通常是 Wi-Fi 链路延迟抖动/丢包导致（指针冻结后闪现追赶），建议插 USB（自动优先 USB）或改善 Wi-Fi；可把「鼠标上报频率」调到 60Hz 缓解
- **`无法读取/独占输入设备`**：把用户加入 `input` 组后重新登录（`sudo usermod -aG input $USER`），用 `tabbridge doctor` 检查
- **无线连不上**：确认平板与电脑在同一局域网、平板“无线调试”已开启；用连接页的扫码/配对码方式，或在无线调试主页面查看当前 `IP:端口`；mDNS 被屏蔽时可手动填写 IP/端口
- **挂载失败**：`sudo apt install python3-fuse fuse3`，确认 `/dev/fuse` 存在；异常退出后先 `fusermount3 -u ~/tablet`
- **没有声音/声音小**：`tabbridge doctor` 查看默认输出设备与音量；蓝牙耳机延迟高（100~300ms），可 `--audio-target` 指定模拟扬声器
- **Linux 上 `adb devices` 看不到 USB 平板**：在连接页点「重新识别 USB（重启 ADB 服务）」；确认 udev 规则存在（`/lib/udev/rules.d/51-android.rules`）并在平板上允许 USB 调试
- **剪贴板不同步**：平板锁屏或后台限制时 Android 可能不发送剪贴板更新（Android 自身限制）；文件/图片剪贴板按设计不同步

---

## 开发与测试

```bash
# 单元测试（无需平板）
python3 -m unittest discover -s tests -v

# 协议自检
python3 -m tabbridge selftest

# 构建托盘客户端
scripts/build_tray.sh

# 重新生成图标（需要 python3-gi + librsvg）
python3 scripts/gen_icons.py
```

重新构建内置的 `scrcpy-server`（可选，需要 scrcpy 源码与 Android SDK）：

```bash
scripts/build_server.sh ~/scrcpy
```

---

## 更新日志

见 [CHANGELOG.md](CHANGELOG.md)。

## 许可证与致谢

本项目使用 [Apache License 2.0](LICENSE)。

内置/参考的开源组件（详见 [NOTICE](NOTICE)）：

- [scrcpy](https://github.com/Genymobile/scrcpy)（Apache-2.0）：控制协议、HID 报告描述符、内置 `scrcpy-server`
- [Gnirehtet](https://github.com/Genymobile/gnirehtet)（Apache-2.0）：USB 反向网络共享（`gnirehtet` 二进制与 APK 来自官方 v2.5.1 release，原样内置）
- 界面：Tauri 2、Vue 3、motion-v、lucide-vue-next、qrcode

所有功能均为本地 ADB 通信，不上传任何数据；日志不记录剪贴板内容。
