//! TabBridge 托盘客户端：Tauri 2 Rust 壳。
//!
//! 负责系统托盘、窗口显示/隐藏（关闭=隐藏到托盘），以及作为 Python 核心
//! （`python3 -m tabbridge`）的进程前端：读取配置、执行配对/连接操作、
//! 启动和停止桥接子进程并把日志/状态转发给前端。

use std::fs;
use std::fs::OpenOptions;
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};
use tauri::image::Image;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, State};

static BRIDGE_PID: AtomicI32 = AtomicI32::new(0);
static LOG_LOCK: Mutex<()> = Mutex::new(());
const LOG_MAX_BYTES: u64 = 2 * 1024 * 1024;
const LOG_KEEP: usize = 5;

fn local_time_parts() -> (i64, u32, u32, u32, u32, u32, u32) {
    unsafe {
        let now = libc::time(std::ptr::null_mut());
        let mut tm: libc::tm = std::mem::zeroed();
        libc::localtime_r(&now, &mut tm);
        let ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.subsec_millis())
            .unwrap_or(0);
        (
            (tm.tm_year + 1900) as i64,
            (tm.tm_mon + 1) as u32,
            tm.tm_mday as u32,
            tm.tm_hour as u32,
            tm.tm_min as u32,
            tm.tm_sec as u32,
            ms,
        )
    }
}

fn log_dir() -> PathBuf {
    if let Ok(dir) = std::env::var("TABBRIDGE_LOG_DIR") {
        if !dir.trim().is_empty() {
            return PathBuf::from(dir);
        }
    }
    if let Ok(xdg) = std::env::var("XDG_STATE_HOME") {
        if !xdg.trim().is_empty() {
            return PathBuf::from(xdg).join("tabbridge").join("logs");
        }
    }
    let home = std::env::var("HOME").unwrap_or_else(|_| "/tmp".to_string());
    PathBuf::from(home)
        .join(".local")
        .join("state")
        .join("tabbridge")
        .join("logs")
}

fn log_path() -> PathBuf {
    log_dir().join("tabbridge.log")
}

fn rotate_log(path: &PathBuf) {
    let size = fs::metadata(path).map(|m| m.len()).unwrap_or(0);
    if size < LOG_MAX_BYTES {
        return;
    }
    let name = path.file_name().and_then(|s| s.to_str()).unwrap_or("tabbridge.log");
    for idx in (1..=LOG_KEEP).rev() {
        let src = path.with_file_name(format!("{name}.{idx}"));
        let dst = path.with_file_name(format!("{name}.{}", idx + 1));
        if src.exists() {
            let _ = fs::rename(&src, &dst);
        }
    }
    let _ = fs::rename(path, path.with_file_name(format!("{name}.1")));
}

fn log_write(line: &str) {
    if std::env::var("TABBRIDGE_NO_LOG_FILE").is_ok() {
        return;
    }
    let _guard = LOG_LOCK.lock();
    let dir = log_dir();
    if fs::create_dir_all(&dir).is_err() {
        return;
    }
    let path = log_path();
    rotate_log(&path);
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(&path) {
        let (y, mo, d, h, mi, s, ms) = local_time_parts();
        let mut text = line.replace('\n', " / ");
        if text.chars().count() > 2000 {
            text = text.chars().take(2000).collect::<String>() + " …(截断)";
        }
        // Build the whole line first and emit it with a single write_all so
        // concurrent appends from the Python process never interleave bytes.
        let full = format!(
            "{:04}-{:02}-{:02} {:02}:{:02}:{:02}.{:03} [{}] {}\n",
            y, mo, d, h, mi, s, ms, std::process::id(), text
        );
        let _ = file.write_all(full.as_bytes());
    }
}

fn log_info(message: &str) {
    log_write(&format!("[rust] {}", message));
}

fn log_from(source: &str, message: &str) {
    log_write(&format!("[{}] {}", source, message));
}

struct Runtime {
    pid: Mutex<Option<u32>>,
    generation: AtomicU64,
    stopping: AtomicBool,
    state: Mutex<String>,
    last_error: Mutex<String>,
    attempt: Mutex<u32>,
    config: Mutex<Option<(Value, bool)>>,
    prefer_usb: AtomicBool,
    current_serial: Mutex<String>,
    auto_switching: AtomicBool,
}

impl Default for Runtime {
    fn default() -> Self {
        Self {
            pid: Mutex::new(None),
            generation: AtomicU64::new(0),
            stopping: AtomicBool::new(false),
            state: Mutex::new("stopped".to_string()),
            last_error: Mutex::new(String::new()),
            attempt: Mutex::new(0),
            config: Mutex::new(None),
            prefer_usb: AtomicBool::new(true),
            current_serial: Mutex::new(String::new()),
            auto_switching: AtomicBool::new(false),
        }
    }
}

const RECONNECT_MAX: u32 = 8;

fn reconnect_delay_ms(attempt: u32) -> u64 {
    match attempt {
        1 => 800,
        2 => 1500,
        3 => 3000,
        4 => 5000,
        5 => 8000,
        6 => 12000,
        7 => 16000,
        _ => 20000,
    }
}

fn python_root() -> Option<PathBuf> {
    if let Ok(p) = std::env::var("TABBRIDGE_PY_ROOT") {
        let pb = PathBuf::from(p);
        if pb.join("tabbridge").join("__init__.py").exists() {
            return Some(pb);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        for anc in exe.ancestors().skip(1).take(8) {
            if anc.join("tabbridge").join("__init__.py").exists() {
                return Some(anc.to_path_buf());
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        if cwd.join("tabbridge").join("__init__.py").exists() {
            return Some(cwd);
        }
    }
    None
}

fn python_command() -> Command {
    let py = std::env::var("TABBRIDGE_PYTHON").unwrap_or_else(|_| "python3".to_string());
    let mut cmd = Command::new(py);
    if let Some(root) = python_root() {
        let existing = std::env::var("PYTHONPATH").unwrap_or_default();
        let joined = if existing.is_empty() {
            root.display().to_string()
        } else {
            format!("{}:{}", root.display(), existing)
        };
        cmd.env("PYTHONPATH", joined);
    }
    cmd.env("PYTHONUNBUFFERED", "1");
    cmd.env("PYTHONIOENCODING", "utf-8");
    cmd
}

fn run_api(action: &str, payload: Option<&Value>) -> Result<Value, String> {
    let mut cmd = python_command();
    cmd.args(["-m", "tabbridge", "api", action]);
    cmd.stdout(Stdio::piped()).stderr(Stdio::piped());
    if payload.is_some() {
        cmd.stdin(Stdio::piped());
    } else {
        cmd.stdin(Stdio::null());
    }
    if action != "info" && action != "discover" {
        log_info(&format!(
            "api {} {}",
            action,
            payload.map(|v| v.to_string()).unwrap_or_default().chars().take(300).collect::<String>()
        ));
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| {
            let msg = format!("无法启动 python3（需要安装 Python 3 与 tabbridge）：{e}");
            log_info(&format!("api {} spawn error: {}", action, msg));
            msg
        })?;
    if let Some(value) = payload {
        if let Some(mut stdin) = child.stdin.take() {
            let _ = stdin.write_all(value.to_string().as_bytes());
        }
    }
    let output = child.wait_with_output().map_err(|e| e.to_string())?;
    let stdout = String::from_utf8_lossy(&output.stdout).to_string();
    let stderr = String::from_utf8_lossy(&output.stderr).to_string();
    if !stderr.trim().is_empty() && action != "info" && action != "discover" {
        log_info(&format!("api {} stderr: {}", action, stderr.trim().chars().take(600).collect::<String>()));
    }
    let line = stdout
        .lines()
        .rev()
        .find(|l| l.trim_start().starts_with('{'))
        .unwrap_or("");
    if line.is_empty() {
        return Err(format!(
            "Python 核心没有返回 JSON（退出码 {:?}）。\nstdout: {}\nstderr: {}",
            output.status.code(),
            stdout.trim(),
            stderr.trim()
        ));
    }
    serde_json::from_str(line)
        .map_err(|e| format!("解析 Python 输出失败：{e}\n输出：{}", line))
}

async fn api_async(action: &'static str, payload: Option<Value>) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || run_api(action, payload.as_ref()))
        .await
        .map_err(|e| e.to_string())?
}

// ---------------------------------------------------------------------------
// Python core commands
// ---------------------------------------------------------------------------

#[tauri::command]
async fn get_info() -> Result<Value, String> {
    api_async("info", None).await
}

#[tauri::command]
async fn save_config(payload: String) -> Result<Value, String> {
    let value: Value = serde_json::from_str(&payload)
        .map_err(|e| format!("无效的保存参数：{e}"))?;
    api_async("save-config", Some(value)).await
}

#[tauri::command]
async fn connection_action(action: String, payload: String) -> Result<Value, String> {
    let action: &'static str = match action.as_str() {
        "pair" => "pair",
        "connect" => "connect",
        "wifi" => "wifi",
        "disconnect" => "disconnect",
        "discover" => "discover",
        "restart-adb" => "restart-adb",
        "qr-start" => "qr-start",
        "qr-poll" => "qr-poll",
        "qr-cancel" => "qr-cancel",
        other => return Err(format!("未知操作：{other}")),
    };
    let value: Value =
        serde_json::from_str(&payload).unwrap_or_else(|_| Value::Object(Default::default()));
    api_async(action, Some(value)).await
}

// ---------------------------------------------------------------------------
// Bridge process management
// ---------------------------------------------------------------------------

fn pstr(value: &Value, key: &str, default: &str) -> String {
    value
        .get(key)
        .and_then(|v| v.as_str())
        .map(|s| s.to_string())
        .unwrap_or_else(|| default.to_string())
}

fn pbool(value: &Value, key: &str, default: bool) -> bool {
    value.get(key).and_then(|v| v.as_bool()).unwrap_or(default)
}

fn pnum(value: &Value, key: &str, default: f64) -> String {
    let n = value.get(key).and_then(|v| v.as_f64()).unwrap_or(default);
    if (n.fract()).abs() < 1e-9 {
        format!("{}", n as i64)
    } else {
        format!("{n}")
    }
}

fn build_run_args(profile: &Value, serial: &str, verbose: bool) -> Vec<String> {
    let mut args: Vec<String> = vec![
        "--toggle-key".into(),
        pstr(profile, "toggle_key", "KEY_INSERT"),
        "--toggle-mouse-button".into(),
        pstr(profile, "toggle_mouse_button", "forward"),
        "--mouse-scale".into(),
        pnum(profile, "mouse_scale", 1.0),
        "--mouse-hz".into(),
        pnum(profile, "mouse_hz", 125.0),
        "--audio-latency-ms".into(),
        pnum(profile, "audio_latency_ms", 50.0),
        "--audio-volume".into(),
        pnum(profile, "audio_volume", 1.0),
        "--probe-seconds".into(),
        pnum(profile, "probe_seconds", 2.0),
        "--mountpoint".into(),
        pstr(profile, "mountpoint", "~/tablet"),
    ];
    let serial = serial.trim();
    if !serial.is_empty() {
        args.push("--serial".into());
        args.push(serial.to_string());
    }
    if !pbool(profile, "clipboard", true) {
        args.push("--no-clipboard".into());
    }
    if pbool(profile, "audio", true) {
        args.push("--audio".into());
        if let Some(target) = profile.get("audio_target").and_then(|v| v.as_str()) {
            if !target.trim().is_empty() {
                args.push("--audio-target".into());
                args.push(target.trim().to_string());
            }
        }
    }
    if pbool(profile, "mount", true) {
        args.push("--mount".into());
    }
    if pbool(profile, "tether", false) {
        args.push("--tether".into());
    }
    if let Some(monitor) = profile.get("edge_monitor").and_then(|v| v.as_str()) {
        if !monitor.trim().is_empty() {
            args.push("--edge-monitor".into());
            args.push(monitor.trim().to_string());
            args.push("--edge-side".into());
            args.push(pstr(profile, "edge_side", "right"));
        }
    }
    if verbose {
        args.push("--verbose".into());
    }
    args
}

fn state_label(state: &str) -> &'static str {
    match state {
        "starting" => "正在启动…",
        "reconnecting" => "正在自动重连…",
        "host" => "运行中 · 电脑模式",
        "tablet" => "运行中 · 平板模式",
        "error" => "已退出（出错）",
        _ => "已停止",
    }
}

fn tray_bytes(state: &str) -> &'static [u8] {
    match state {
        "starting" | "reconnecting" => include_bytes!("../icons/tray-starting.png"),
        "host" => include_bytes!("../icons/tray-host.png"),
        "tablet" => include_bytes!("../icons/tray-tablet.png"),
        "error" => include_bytes!("../icons/tray-error.png"),
        _ => include_bytes!("../icons/tray-stopped.png"),
    }
}

fn update_tray(app: &AppHandle, state: &str) {
    if let Some(tray) = app.tray_by_id("main") {
        if let Ok(image) = Image::from_bytes(tray_bytes(state)) {
            let _ = tray.set_icon(Some(image));
        }
        let _ = tray.set_tooltip(Some(format!("TabBridge — {}", state_label(state))));
    }
}

fn set_state(app: &AppHandle, runtime: &Runtime, state: &str, error: Option<&str>) {
    {
        let mut st = runtime.state.lock().unwrap();
        *st = state.to_string();
    }
    {
        let mut err = runtime.last_error.lock().unwrap();
        match error {
            Some(msg) => *err = msg.to_string(),
            None if state != "error" && state != "reconnecting" => err.clear(),
            None => {}
        }
    }
    let last_error = runtime.last_error.lock().unwrap().clone();
    log_info(&format!(
        "state -> {}{}",
        state,
        if last_error.is_empty() { String::new() } else { format!(" (error: {})", last_error) }
    ));
    update_tray(app, state);
    let _ = app.emit(
        "bridge-state",
        json!({ "state": state, "lastError": last_error }),
    );
}

fn toggle_hint(runtime: &Runtime) -> String {
    let cfg = runtime.config.lock().unwrap().clone();
    let Some((profile, _verbose)) = cfg else {
        return String::new();
    };
    let key = pstr(&profile, "toggle_key", "KEY_INSERT");
    let side = match pstr(&profile, "toggle_mouse_button", "forward").as_str() {
        "forward" => " 或点击鼠标前进侧键",
        "back" => " 或点击鼠标后退侧键",
        "both" => " 或点击鼠标侧键",
        _ => "",
    };
    format!("按 {key}{side} 切换平板 / 电脑")
}

fn handle_line(app: &AppHandle, generation: u64, line: String) {
    let runtime = app.state::<Runtime>();
    if runtime.generation.load(Ordering::SeqCst) != generation {
        return;
    }
    if line.starts_with("警告：")
        || line.contains("错误：")
        || line.contains("Traceback")
        || line.contains("失败")
    {
        *runtime.last_error.lock().unwrap() = line.clone();
    }
    log_from("bridge", &line);
    let _ = app.emit("bridge-log", &line);
    if line.starts_with("连接方式：") {
        if let Some(rest) = line.split('（').nth(1) {
            if let Some(serial) = rest.split('）').next() {
                *runtime.current_serial.lock().unwrap() = serial.trim().to_string();
            }
        }
    }
    if line.starts_with("警告：") {
        let _ = app.emit("bridge-warning", json!({ "message": line }));
    }
    let next = if line.contains("已进入平板模式") {
        Some("tablet")
    } else if line.contains("已回到电脑模式") {
        Some("host")
    } else if line.contains("电脑模式：按") {
        Some("host")
    } else {
        None
    };
    if let Some(state) = next {
        let prev = runtime.state.lock().unwrap().clone();
        *runtime.attempt.lock().unwrap() = 0;
        set_state(app, &runtime, state, None);
        let hint = toggle_hint(&runtime);
        match (prev.as_str(), state) {
            ("reconnecting", "host") => {
                let _ = app.emit("bridge-log", "已自动重新连接到平板");
                notify_desktop(
                    app,
                    "TabBridge 已重新连接",
                    &format!("已恢复电脑模式 · {hint}"),
                );
            }
            ("reconnecting", "tablet") => {
                let _ = app.emit("bridge-log", "已自动重新连接到平板");
                notify_desktop(
                    app,
                    "TabBridge 已重新连接",
                    "已恢复平板模式（键鼠已交给平板）",
                );
            }
            ("starting", "host") => {
                notify_desktop(
                    app,
                    "TabBridge 桥接已启动",
                    &format!("运行中 · 电脑模式 · {hint}"),
                );
            }
            ("starting", "tablet") => {
                notify_desktop(
                    app,
                    "TabBridge 已进入平板模式",
                    "电脑键鼠已被接管，已交给平板",
                );
            }
            ("host", "tablet") => {
                notify_desktop(
                    app,
                    "TabBridge 已进入平板模式",
                    "电脑键鼠已被接管，已交给平板",
                );
            }
            ("tablet", "host") => {
                notify_desktop(
                    app,
                    "TabBridge 已回到电脑模式",
                    "键鼠已归还电脑",
                );
            }
            _ => {}
        }
    }
}

fn notify_desktop(app: &AppHandle, title: &str, body: &str) {
    let visible = app
        .get_webview_window("main")
        .map(|w| {
            w.is_visible().unwrap_or(false) && !w.is_minimized().unwrap_or(false)
        })
        .unwrap_or(false);
    if visible {
        return;
    }
    log_from("notify", &format!("{}: {}", title, body));
    let title = title.to_string();
    let body = body.to_string();
    std::thread::spawn(move || {
        let _ = Command::new("notify-send")
            .args(["-a", "TabBridge", "-i", "tabbridge", "-t", "6000", &title, &body])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    });
}

fn spawn_reader<R: Read + Send + 'static>(app: AppHandle, reader: R, generation: u64) {
    std::thread::spawn(move || {
        let buf = BufReader::new(reader);
        for line in buf.lines() {
            match line {
                Ok(text) => handle_line(&app, generation, text),
                Err(_) => break,
            }
        }
    });
}

fn spawn_child(
    app: &AppHandle,
    profile: &Value,
    serial: &str,
    verbose: bool,
    initial_state: &str,
) -> Result<u32, String> {
    let runtime = app.state::<Runtime>();
    let args = build_run_args(profile, serial, verbose);
    log_info(&format!(
        "spawn bridge (state={}, verbose={}): tabbridge run {}",
        initial_state,
        verbose,
        args.join(" ")
    ));
    let mut cmd = python_command();
    cmd.arg("-u")
        .arg("-m")
        .arg("tabbridge")
        .arg("run")
        .args(&args);
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("无法启动 python3（需要安装 Python 3 与 tabbridge）：{e}"))?;
    let pid = child.id();
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();

    let generation = runtime.generation.fetch_add(1, Ordering::SeqCst) + 1;
    runtime.stopping.store(false, Ordering::SeqCst);
    *runtime.pid.lock().unwrap() = Some(pid);
    *runtime.current_serial.lock().unwrap() = serial.to_string();
    BRIDGE_PID.store(pid as i32, Ordering::SeqCst);
    set_state(app, &runtime, initial_state, None);

    if let Some(out) = stdout {
        spawn_reader(app.clone(), out, generation);
    }
    if let Some(err) = stderr {
        spawn_reader(app.clone(), err, generation);
    }

    let app_wait = app.clone();
    let profile_wait = profile.clone();
    std::thread::spawn(move || {
        wait_child(app_wait, generation, child, profile_wait, verbose);
    });
    Ok(pid)
}

fn wait_child(
    app: AppHandle,
    generation: u64,
    mut child: std::process::Child,
    profile: Value,
    verbose: bool,
) {
    let status = child.wait();
    let runtime = app.state::<Runtime>();
    if runtime.generation.load(Ordering::SeqCst) != generation {
        return;
    }
    let clear_pid = || {
        *runtime.pid.lock().unwrap() = None;
        BRIDGE_PID.store(0, Ordering::SeqCst);
    };
    let code = status.ok().and_then(|s| s.code());
    let stopping = runtime.stopping.load(Ordering::SeqCst);
    log_info(&format!(
        "bridge exited code={:?} stopping={} attempt={}",
        code, stopping, *runtime.attempt.lock().unwrap()
    ));
    if stopping
        || matches!(code, Some(0) | Some(15) | Some(130) | Some(137) | Some(143))
        || code.is_none()
    {
        set_state(&app, &runtime, "stopped", None);
        clear_pid();
        return;
    }

    let prior_attempt = *runtime.attempt.lock().unwrap();
    let last = runtime.last_error.lock().unwrap().clone();
    let reason = if code == Some(4) {
        if last.is_empty() {
            "与平板的连接断开（无线调试端口可能变化）".to_string()
        } else {
            last
        }
    } else if !last.is_empty() {
        last
    } else {
        format!(
            "桥接进程已退出（退出码 {}）",
            code.map(|c| c.to_string())
                .unwrap_or_else(|| "信号".to_string())
        )
    };

    // Auto-reconnect after a lost connection (exit code 4) and while already
    // in the reconnect retry loop. Plain startup configuration errors (e.g.
    // no device chosen manually) just report the error once.
    let should_reconnect = code == Some(4) || prior_attempt > 0;
    if !should_reconnect {
        let _ = app.emit("bridge-log", format!("桥接异常退出：{reason}"));
        set_state(&app, &runtime, "error", Some(&reason));
        clear_pid();
        let title = if prior_attempt == 0 {
            "TabBridge 启动失败"
        } else {
            "TabBridge 桥接出错退出"
        };
        notify_desktop(&app, title, &reason);
        return;
    }

    let attempt = prior_attempt + 1;
    if attempt > RECONNECT_MAX {
        let msg = format!("自动重连失败（已尝试 {RECONNECT_MAX} 次）：{reason}");
        let _ = app.emit("bridge-log", &msg);
        set_state(&app, &runtime, "error", Some(&msg));
        clear_pid();
        notify_desktop(&app, "TabBridge 自动重连失败", &msg);
        return;
    }
    *runtime.attempt.lock().unwrap() = attempt;
    let delay_ms = reconnect_delay_ms(attempt);
    let log_msg = format!(
        "连接中断：{}；{} 秒后进行第 {}/{} 次自动重连",
        reason,
        delay_ms as f64 / 1000.0,
        attempt,
        RECONNECT_MAX
    );
    let _ = app.emit("bridge-log", &log_msg);
    let _ = app.emit(
        "bridge-reconnect",
        json!({ "attempt": attempt, "max": RECONNECT_MAX, "delayMs": delay_ms, "reason": reason }),
    );
    set_state(&app, &runtime, "reconnecting", Some(&reason));
    clear_pid();
    if attempt == 1 {
        // Only notify once per disconnect; later retries stay quiet and only
        // update tray/UI state. Success or final failure notify again below.
        notify_desktop(
            &app,
            "TabBridge 连接断开，正在自动重连",
            &format!("{}（最多自动尝试 {} 次）", reason, RECONNECT_MAX),
        );
    }

    let steps = ((delay_ms as f64) / 100.0).ceil() as u64;
    for _ in 0..steps {
        std::thread::sleep(Duration::from_millis(100));
        if runtime.stopping.load(Ordering::SeqCst)
            || runtime.generation.load(Ordering::SeqCst) != generation
        {
            return;
        }
    }
    if runtime.stopping.load(Ordering::SeqCst)
        || runtime.generation.load(Ordering::SeqCst) != generation
    {
        return;
    }
    let _ = app.emit(
        "bridge-log",
        format!("正在自动重连（第 {}/{} 次，自动查找最新无线端口）…", attempt, RECONNECT_MAX),
    );
    // Empty serial = auto: Python reconnects the remembered wireless host via
    // mDNS (`_adb-tls-connect._tcp`), picking up a rotated wireless port.
    if let Err(err) = spawn_child(&app, &profile, "", verbose, "reconnecting") {
        let msg = format!("自动重连无法启动桥接进程：{err}");
        let _ = app.emit("bridge-log", &msg);
        set_state(&app, &runtime, "error", Some(&msg));
        notify_desktop(&app, "TabBridge 自动重连失败", &msg);
    }
}

fn start_bridge_impl(
    app: &AppHandle,
    profile: &Value,
    serial: &str,
    verbose: bool,
) -> Result<Value, String> {
    let _ = stop_bridge_impl(app);
    let runtime = app.state::<Runtime>();
    *runtime.attempt.lock().unwrap() = 0;
    *runtime.config.lock().unwrap() = Some((profile.clone(), verbose));
    let pid = spawn_child(app, profile, serial, verbose, "starting")?;
    Ok(json!({ "ok": true, "pid": pid }))
}

fn stop_bridge_impl(app: &AppHandle) -> Value {
    let runtime = app.state::<Runtime>();
    let pid = *runtime.pid.lock().unwrap();
    let Some(pid) = pid else {
        // No running child: cancel any pending auto-reconnect sleep/retry.
        let current_state = runtime.state.lock().unwrap().clone();
        let was_reconnecting = current_state == "reconnecting" || current_state == "starting";
        runtime.stopping.store(true, Ordering::SeqCst);
        *runtime.attempt.lock().unwrap() = 0;
        if was_reconnecting {
            runtime.generation.fetch_add(1, Ordering::SeqCst);
            set_state(app, &runtime, "stopped", None);
        }
        return json!({ "ok": true, "state": *runtime.state.lock().unwrap() });
    };
    runtime.stopping.store(true, Ordering::SeqCst);
    *runtime.attempt.lock().unwrap() = 0;
    log_info(&format!("stopping bridge pid={}", pid));
    let _ = app.emit("bridge-log", "正在停止桥接…");
    unsafe {
        libc::kill(pid as i32, libc::SIGTERM);
    }
    for _ in 0..60 {
        if runtime.pid.lock().unwrap().is_none() {
            break;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    if let Some(pid) = *runtime.pid.lock().unwrap() {
        unsafe {
            libc::kill(pid as i32, libc::SIGKILL);
        }
        for _ in 0..15 {
            if runtime.pid.lock().unwrap().is_none() {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
    json!({ "ok": true, "state": *runtime.state.lock().unwrap() })
}

#[tauri::command]
async fn start_bridge(app: AppHandle, payload: String) -> Result<Value, String> {
    let parsed: Value =
        serde_json::from_str(&payload).map_err(|e| format!("无效的启动参数：{e}"))?;
    let profile = parsed
        .get("profile")
        .cloned()
        .unwrap_or_else(|| json!({}));
    let serial = parsed
        .get("serial")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let verbose = parsed
        .get("verbose")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let prefer_usb = parsed
        .get("prefer_usb")
        .and_then(|v| v.as_bool())
        .unwrap_or(true);
    {
        let runtime = app.state::<Runtime>();
        runtime.prefer_usb.store(prefer_usb, Ordering::SeqCst);
    }
    tauri::async_runtime::spawn_blocking(move || start_bridge_impl(&app, &profile, &serial, verbose))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn stop_bridge(app: AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || stop_bridge_impl(&app))
        .await
        .map_err(|e| e.to_string())
}

#[tauri::command]
fn bridge_status(runtime: State<'_, Runtime>) -> Value {
    json!({
        "state": *runtime.state.lock().unwrap(),
        "lastError": *runtime.last_error.lock().unwrap(),
        "currentSerial": *runtime.current_serial.lock().unwrap(),
        "preferUsb": runtime.prefer_usb.load(Ordering::SeqCst),
    })
}

#[tauri::command]
fn log_path_info() -> Value {
    json!({ "dir": log_dir().to_string_lossy(), "file": log_path().to_string_lossy() })
}

#[tauri::command]
fn read_log_tail(lines: u64) -> String {
    let path = log_path();
    let Ok(mut file) = fs::File::open(&path) else {
        return String::new();
    };
    let size = file.metadata().map(|m| m.len()).unwrap_or(0);
    let want = lines.clamp(1, 5000);
    let window: u64 = (want * 220).min(512 * 1024).min(size.max(1));
    if size > window {
        let _ = file.seek(SeekFrom::Start(size - window));
    }
    let mut buf = Vec::new();
    let _ = file.read_to_end(&mut buf);
    let text = String::from_utf8_lossy(&buf).to_string();
    let mut picked: Vec<&str> = text.lines().collect();
    if (picked.len() as u64) > want {
        let start = picked.len() - want as usize;
        picked = picked[start..].to_vec();
    }
    picked.join("\n")
}

#[tauri::command]
fn open_log_dir() -> Result<Value, String> {
    let dir = log_dir();
    let _ = fs::create_dir_all(&dir);
    Command::new("xdg-open")
        .arg(&dir)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("无法打开日志目录：{e}"))?;
    Ok(json!({ "ok": true, "dir": dir.to_string_lossy() }))
}

#[tauri::command]
fn write_ui_log(line: String) {
    log_from("ui", &line);
}

// ---------------------------------------------------------------------------
// Autostart
// ---------------------------------------------------------------------------

fn autostart_file() -> Option<PathBuf> {
    let base = std::env::var("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .ok()
        .or_else(|| {
            std::env::var("HOME")
                .ok()
                .map(|h| PathBuf::from(h).join(".config"))
        })?;
    Some(base.join("autostart").join("tabbridge-tray.desktop"))
}

#[tauri::command]
fn get_autostart() -> bool {
    autostart_file().map(|p| p.exists()).unwrap_or(false)
}

#[tauri::command]
fn set_autostart(enabled: bool) -> Result<Value, String> {
    let Some(path) = autostart_file() else {
        return Err("找不到用户配置目录".into());
    };
    if enabled {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        let exe_str = exe.to_string_lossy().to_string();
        let exec = if exe_str.contains(' ') {
            format!("\"{exe_str}\"")
        } else {
            exe_str
        };
        let content = format!(
            "[Desktop Entry]\n\
             Type=Application\n\
             Name=TabBridge 托盘\n\
             Comment=后台运行 TabBridge 并在系统托盘显示\n\
             Exec={exec}\n\
             Icon=tabbridge\n\
             Terminal=false\n\
             StartupNotify=false\n\
             X-GNOME-Autostart-enabled=true\n"
        );
        fs::write(&path, content).map_err(|e| format!("写入自启动文件失败：{e}"))?;
    } else if path.exists() {
        fs::remove_file(&path).map_err(|e| format!("删除自启动文件失败：{e}"))?;
    }
    Ok(json!({ "ok": true, "enabled": enabled }))
}

// ---------------------------------------------------------------------------
// Tray / window / lifecycle
// ---------------------------------------------------------------------------

fn show_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_focus();
    }
}

fn quit_app(app: &AppHandle) {
    // MUST NOT block the GTK main thread here: stopping the bridge makes the
    // wait thread call set_state() -> tray icon/tooltip updates, which need
    // the main loop. Blocking the main loop inside this tray menu callback
    // deadlocked the app on "Exit" while connected.
    log_info("quit requested");
    let app = app.clone();
    std::thread::spawn(move || {
        let _ = stop_bridge_impl(&app);
        log_info("exiting tray");
        app.exit(0);
        // Safety net: if the event loop does not quit for any reason, make
        // sure the process actually exits (the bridge child is already gone).
        std::thread::sleep(Duration::from_secs(3));
        std::process::exit(0);
    });
}

fn adb_bin() -> String {
    std::env::var("ADB").unwrap_or_else(|_| "adb".to_string())
}

fn adb_usb_serials() -> Vec<String> {
    let output = Command::new(adb_bin()).arg("devices").output();
    let Ok(output) = output else {
        return Vec::new();
    };
    let text = String::from_utf8_lossy(&output.stdout);
    let mut usb = Vec::new();
    for line in text.lines().skip(1) {
        let parts: Vec<&str> = line.split_whitespace().collect();
        if parts.len() >= 2 && parts[1] == "device" && !parts[0].contains(':') {
            usb.push(parts[0].to_string());
        }
    }
    usb
}

fn maybe_auto_switch_to_usb(app: &AppHandle) {
    let runtime = app.state::<Runtime>();
    if !runtime.prefer_usb.load(Ordering::SeqCst) {
        return;
    }
    if runtime.auto_switching.load(Ordering::SeqCst) {
        return;
    }
    let state = runtime.state.lock().unwrap().clone();
    if !(state == "host" || state == "tablet") {
        return;
    }
    if runtime.pid.lock().unwrap().is_none() {
        return;
    }
    let current = runtime.current_serial.lock().unwrap().clone();
    // Only switch when the bridge is currently on a wireless transport.
    if !current.contains(':') {
        return;
    }
    let usb = adb_usb_serials();
    let Some(usb_serial) = usb.first().cloned() else {
        return;
    };
    let config = runtime.config.lock().unwrap().clone();
    let Some((profile, verbose)) = config else {
        return;
    };
    if runtime
        .auto_switching
        .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .is_err()
    {
        return;
    }
    log_info(&format!(
        "检测到 USB 有线连接 {}，自动从无线 {} 切换到 USB",
        usb_serial, current
    ));
    let _ = app.emit(
        "bridge-log",
        format!("检测到 USB 有线连接 {}，正在自动从无线切换到 USB 有线…", usb_serial),
    );
    let app_handle = app.clone();
    std::thread::spawn(move || {
        // serial "" = auto -> Python prefers USB now that it is present.
        let result = start_bridge_impl(&app_handle, &profile, "", verbose);
        if let Err(err) = result {
            log_info(&format!("自动切换到 USB 失败：{}", err));
            let _ = app_handle.emit("bridge-log", format!("自动切换到 USB 失败：{}", err));
        }
        app_handle.state::<Runtime>().auto_switching.store(false, Ordering::SeqCst);
    });
}

fn spawn_usb_watcher(app: AppHandle) {
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_millis(2000));
        maybe_auto_switch_to_usb(&app);
    });
}

fn setup_tray(app: &tauri::App) -> tauri::Result<()> {
    let open = MenuItem::with_id(app, "open", "打开主界面", true, None::<&str>)?;
    let toggle = MenuItem::with_id(app, "toggle", "启动 / 停止桥接", true, None::<&str>)?;
    let restart = MenuItem::with_id(app, "restart", "重启桥接", true, None::<&str>)?;
    let separator = PredefinedMenuItem::separator(app)?;
    let quit = MenuItem::with_id(app, "quit", "退出 TabBridge", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open, &toggle, &restart, &separator, &quit])?;

    TrayIconBuilder::with_id("main")
        .icon(Image::from_bytes(include_bytes!("../icons/tray-stopped.png"))?)
        .tooltip("TabBridge — 已停止")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "open" => show_window(app),
            "toggle" => {
                log_info("tray menu: toggle");
                show_window(app);
                let _ = app.emit("tray-action", "toggle");
            }
            "restart" => {
                log_info("tray menu: restart");
                show_window(app);
                let _ = app.emit("tray-action", "restart");
            }
            "quit" => {
                log_info("tray menu: quit");
                quit_app(app)
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                let app = tray.app_handle();
                show_window(app);
                let _ = app.emit("tray-action", "open");
            }
        })
        .build(app)?;
    Ok(())
}

extern "C" fn handle_signal(_sig: libc::c_int) {
    let pid = BRIDGE_PID.load(Ordering::SeqCst);
    if pid > 0 {
        unsafe {
            libc::kill(pid, libc::SIGTERM);
        }
    }
    unsafe {
        libc::_exit(0);
    }
}

fn register_signals() {
    unsafe {
        libc::signal(libc::SIGTERM, handle_signal as *const () as usize);
        libc::signal(libc::SIGINT, handle_signal as *const () as usize);
    }
}

fn main() {
    log_info(&format!(
        "==== tabbridge-tray start pid={} args={:?} ====",
        std::process::id(),
        std::env::args().collect::<Vec<_>>()
    ));
    std::panic::set_hook(Box::new(|info| {
        log_from("rust", &format!("PANIC: {}", info));
    }));

    let sock_path = std::env::temp_dir().join(format!(
        "tabbridge-tauri-{}.sock",
        unsafe { libc::getuid() }
    ));

    if sock_path.exists() {
        if let Ok(mut stream) = UnixStream::connect(&sock_path) {
            let _ = stream.write_all(b"show");
            return;
        }
        let _ = fs::remove_file(&sock_path);
    }
    let listener = UnixListener::bind(&sock_path).ok();
    let sock_cleanup = sock_path.clone();

    let app = tauri::Builder::default()
        .manage(Runtime::default())
        .invoke_handler(tauri::generate_handler![
            get_info,
            save_config,
            connection_action,
            start_bridge,
            stop_bridge,
            bridge_status,
            get_autostart,
            set_autostart,
            log_path_info,
            read_log_tail,
            open_log_dir,
            write_ui_log
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            if let Some(listener) = listener {
                std::thread::spawn(move || {
                    for stream in listener.incoming() {
                        if stream.is_ok() {
                            show_window(&handle);
                            let _ = handle.emit("tray-action", "open");
                        }
                    }
                });
            }
            setup_tray(app)?;
            register_signals();
            spawn_usb_watcher(app.handle().clone());
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building TabBridge");

    app.run(|_app_handle, _event| {});
    let _ = fs::remove_file(sock_cleanup);
}
