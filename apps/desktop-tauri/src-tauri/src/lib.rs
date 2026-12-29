use serde::Serialize;
use std::collections::HashSet;
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Component, Path, PathBuf};
use std::process::{Child, Command, Stdio};
#[cfg(unix)]
use std::sync::atomic::AtomicI32;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::webview::NewWindowResponse;
use tauri::{AppHandle, Emitter, Manager, RunEvent, State, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_dialog::DialogExt;

pub const DEFAULT_LOOPBACK_PORT: u16 = 8094;
const SIDECAR_BIN_NAME: &str = "nosignalmesh-node";
const HEALTH_POLL_INTERVAL_MS: u64 = 350;
const HEALTH_STARTUP_TIMEOUT_SECS: u64 = 25;
const GRACEFUL_SHUTDOWN_TIMEOUT_MS: u64 = 2500;

/// Configuration passed to the `nosignalmesh-node` sidecar process.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SidecarConfig {
    pub port: u16,
    pub state_dir: PathBuf,
    pub zim_dir: PathBuf,
    pub extra_args: Vec<String>,
}

/// Resolved sidecar executable path and how it was discovered.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ResolvedBinary {
    pub path: PathBuf,
    pub source: &'static str,
}

/// Summary of an offline `.zim` archive available from the local node.
#[derive(Debug, Clone, Serialize)]
pub struct ZimArchiveSummary {
    pub archive_id: String,
    pub title: String,
    pub filename: String,
    pub viewer_url: String,
    pub download_url: String,
    pub is_ui_pack: bool,
    pub has_viewer: bool,
    pub size_bytes: Option<u64>,
}

/// Snapshot returned by the `get_node_status` and `restart_node` Tauri commands.
#[derive(Debug, Clone, Serialize)]
pub struct NodeStatusSnapshot {
    pub app_version: String,
    pub state: String,
    pub running: bool,
    pub healthy: bool,
    pub port: u16,
    pub pid: Option<u32>,
    pub base_url: String,
    pub mesh_url: String,
    pub map_viewer_url: Option<String>,
    pub drive_nav_url: Option<String>,
    pub ham_rf_url: Option<String>,
    pub health_url: String,
    pub catalog_url: String,
    pub binary_path: Option<String>,
    pub binary_source: Option<String>,
    pub state_dir: String,
    pub zim_dir: String,
    pub log_path: String,
    pub archives: Vec<ZimArchiveSummary>,
    pub last_error: Option<String>,
}

/// Result returned by `import_zim_file`.
#[derive(Debug, Clone, Serialize)]
pub struct ImportZimResult {
    pub cancelled: bool,
    pub filename: Option<String>,
    pub dest_path: Option<String>,
    pub bytes_copied: u64,
    pub already_present: bool,
}

/// Pure sidecar CLI argument builder.
pub fn build_sidecar_args(cfg: &SidecarConfig) -> Vec<String> {
    let mut args = vec![
        "--listen".to_string(),
        format!("127.0.0.1:{}", cfg.port),
        "--state-dir".to_string(),
        cfg.state_dir.to_string_lossy().into_owned(),
        "--zim-dir".to_string(),
        cfg.zim_dir.to_string_lossy().into_owned(),
        "--no-open".to_string(),
    ];
    args.extend(cfg.extra_args.iter().cloned());
    args
}

pub fn format_base_url(port: u16) -> String {
    format!("http://127.0.0.1:{port}")
}

pub fn format_health_url(port: u16) -> String {
    format!("{}/api/mesh/health", format_base_url(port))
}

pub fn format_mesh_url(port: u16) -> String {
    format!("{}/mesh/", format_base_url(port))
}

pub fn format_mesh_url_with_token(port: u16, token: &str) -> String {
    let trimmed = token.trim();
    if trimmed.is_empty() {
        format_mesh_url(port)
    } else {
        format!("{}/mesh/?desktop_token={trimmed}", format_base_url(port))
    }
}

/// Generates a per-launch 256-bit CSPRNG lowercase hex token passed exclusively via child env
/// (`NOSIGNAL_DESKTOP_EMBED_TOKEN`) so the embedded Mesh Console iframe passes strict CSRF gates.
pub fn generate_desktop_embed_token() -> String {
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).expect("OS CSPRNG unavailable for desktop embed token");
    let mut hex = String::with_capacity(64);
    for b in bytes {
        use std::fmt::Write as _;
        let _ = write!(&mut hex, "{b:02x}");
    }
    hex
}

fn is_starter_zim_or_idx(path: &Path) -> bool {
    if !path.is_file() {
        return false;
    }
    let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
        return false;
    };
    let lower = name.to_ascii_lowercase();
    lower.ends_with(".zim") || lower.ends_with(".zim.idx")
}

fn is_bundled_first_party_ui_zim(file_name: &str) -> bool {
    matches!(
        file_name.to_ascii_lowercase().as_str(),
        "openmapzim_viewer.zim" | "nosignal_ui_drive.zim" | "nosignal_ui_ham.zim"
    )
}

fn files_match_bytes(a: &Path, b: &Path) -> bool {
    let (Ok(ma), Ok(mb)) = (fs::metadata(a), fs::metadata(b)) else {
        return false;
    };
    if ma.len() != mb.len() {
        return false;
    }
    let (Ok(mut fa), Ok(mut fb)) = (fs::File::open(a), fs::File::open(b)) else {
        return false;
    };
    let mut buf_a = [0u8; 65536];
    let mut buf_b = [0u8; 65536];
    loop {
        let Ok(na) = fa.read(&mut buf_a) else {
            return false;
        };
        let Ok(nb) = fb.read(&mut buf_b) else {
            return false;
        };
        if na != nb || buf_a[..na] != buf_b[..nb] {
            return false;
        }
        if na == 0 {
            return true;
        }
    }
}

fn copy_starter_file_atomic(src: &Path, zim_dir: &Path, overwrite: bool) -> Result<(), String> {
    let file_name = src
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or_else(|| "invalid starter filename".to_string())?;
    let mut comps = Path::new(file_name).components();
    match (comps.next(), comps.next()) {
        (Some(Component::Normal(_)), None) => {}
        _ => return Err(format!("unsafe starter filename rejected: {file_name:?}")),
    }
    let dest = zim_dir.join(file_name);
    if dest.exists() && !overwrite {
        return Ok(());
    }
    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let tmp_dest = zim_dir.join(format!(".{file_name}.{stamp}.seeding"));
    if let Err(e) = fs::copy(src, &tmp_dest) {
        let _ = fs::remove_file(&tmp_dest);
        return Err(format!("failed to copy starter {file_name}: {e}"));
    }
    if let Err(e) = fs::rename(&tmp_dest, &dest) {
        if overwrite && dest.exists() {
            let _ = fs::remove_file(&dest);
            if let Err(e2) = fs::rename(&tmp_dest, &dest) {
                let _ = fs::remove_file(&tmp_dest);
                return Err(format!("failed to replace starter {file_name}: {e2}"));
            }
        } else {
            let _ = fs::remove_file(&tmp_dest);
            return Err(format!("failed to finalize starter {file_name}: {e}"));
        }
    }
    Ok(())
}

fn sanitize_marker_version(app_version: &str) -> String {
    let cleaned: String = app_version
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '.' || c == '-' || c == '_' {
                c
            } else {
                '_'
            }
        })
        .collect();
    if cleaned.is_empty() {
        "unknown".to_string()
    } else {
        cleaned
    }
}

/// Idempotently seeds bundled starter `.zim` & `.zim.idx` archives (`openmapzim_viewer.zim`,
/// `nosignal_ui_drive.zim`, `nosignal_ui_ham.zim`, and `openmapzim_world_base.zim{,.idx}`) from
/// Tauri app resources into `zim_dir` once per app version.
///
/// On an app upgrade (new `app_version` marker), existing bundled first-party UI ZIMs whose bytes
/// differ from the newly bundled app copy are atomically refreshed so upgrading users immediately
/// receive updated UIs, while existing map data packs are never overwritten and same-version user
/// deletions are respected.
pub fn seed_starter_zims_for_version(
    resource_dir: &Path,
    zim_dir: &Path,
    state_dir: &Path,
    app_version: &str,
) -> usize {
    let marker = state_dir.join(format!(
        ".starter_zims_seeded_v3_{}",
        sanitize_marker_version(app_version)
    ));
    if marker.exists() {
        return 0;
    }
    let candidates = [
        resource_dir.join("starter-zims"),
        resource_dir.join("resources").join("starter-zims"),
    ];
    let Some(src_dir) = candidates.into_iter().find(|p| p.is_dir()) else {
        return 0;
    };
    let Ok(entries) = fs::read_dir(&src_dir) else {
        return 0;
    };
    let mut starter_files: Vec<PathBuf> = entries
        .flatten()
        .map(|e| e.path())
        .filter(|p| is_starter_zim_or_idx(p))
        .collect();
    if starter_files.is_empty() {
        return 0;
    }
    starter_files.sort();
    let _ = fs::create_dir_all(zim_dir);
    let _ = fs::create_dir_all(state_dir);

    let mut seeded = 0usize;
    for src in &starter_files {
        let Some(fname) = src.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        let dest = zim_dir.join(fname);
        let overwrite = if dest.exists() {
            if is_bundled_first_party_ui_zim(fname) && !files_match_bytes(src, &dest) {
                true
            } else {
                continue;
            }
        } else {
            false
        };
        if copy_starter_file_atomic(src, zim_dir, overwrite).is_ok() {
            seeded += 1;
        }
    }
    let _ = fs::write(&marker, format!("version={app_version}\nseeded={seeded}\n"));
    seeded
}

pub fn seed_starter_zims_once(resource_dir: &Path, zim_dir: &Path, state_dir: &Path) -> usize {
    seed_starter_zims_for_version(resource_dir, zim_dir, state_dir, env!("CARGO_PKG_VERSION"))
}

pub fn format_catalog_url(port: u16) -> String {
    format!("{}/api/catalog.json", format_base_url(port))
}

pub fn format_content_url(port: u16, archive_id: &str) -> Result<String, String> {
    let trimmed = archive_id.trim();
    if trimmed.is_empty()
        || trimmed.contains('/')
        || trimmed.contains('\\')
        || trimmed.contains("..")
        || trimmed.chars().any(|c| c.is_whitespace())
    {
        return Err(format!("invalid archive_id: {archive_id:?}"));
    }
    Ok(format!("{}/content/{trimmed}/index.html", format_base_url(port)))
}

/// Strict air-gap navigation validator: permits ONLY `http://127.0.0.1:<active_port>/...`
/// (normalizing `http://localhost:<active_port>/...` to `127.0.0.1`).
pub fn validate_local_navigation_url(port: u16, candidate: &str) -> Result<String, String> {
    let trimmed = candidate.trim();
    if trimmed.is_empty() {
        return Err("URL cannot be empty".to_string());
    }
    if trimmed.starts_with('/') && !trimmed.starts_with("//") {
        return Ok(format!("{}{}", format_base_url(port), trimmed));
    }
    let base_v4 = format_base_url(port);
    let expected_prefix = format!("{base_v4}/");
    if trimmed == base_v4 {
        return Ok(format_mesh_url(port));
    }
    if trimmed.starts_with(&expected_prefix) {
        return Ok(trimmed.to_string());
    }
    let localhost_base = format!("http://localhost:{port}");
    let localhost_prefix = format!("{localhost_base}/");
    if trimmed == localhost_base {
        return Ok(format_mesh_url(port));
    }
    if let Some(rest) = trimmed.strip_prefix(&localhost_prefix) {
        return Ok(format!("{expected_prefix}{rest}"));
    }
    Err(format!(
        "blocked non-loopback navigation URL (only {expected_prefix}* is permitted)"
    ))
}

/// Strict external browser URL allowlist for official NoSignalMaps release notes and docs links.
/// Blocks every non-HTTPS URL and every origin outside `github.com/nosignal-org/` and `nosignalmaps.com/`.
pub fn validate_external_docs_url(candidate: &str) -> Result<String, String> {
    let trimmed = candidate.trim();
    if trimmed.is_empty() || trimmed.chars().any(|c| c.is_whitespace() || c.is_control()) {
        return Err("invalid external URL".to_string());
    }
    let allowed = trimmed == "https://nosignalmaps.com"
        || trimmed.starts_with("https://nosignalmaps.com/")
        || trimmed == "https://github.com/nosignal-org"
        || trimmed.starts_with("https://github.com/nosignal-org/");
    if !allowed {
        return Err(
            "blocked external URL (only https://github.com/nosignal-org/* and https://nosignalmaps.com/* are permitted)"
                .to_string(),
        );
    }
    Ok(trimmed.to_string())
}

fn open_os_url(url: &str) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let mut cmd = {
        let mut c = Command::new("open");
        c.arg(url);
        c
    };

    #[cfg(target_os = "windows")]
    let mut cmd = {
        let mut c = Command::new("rundll32");
        c.args(["url.dll,FileProtocolHandler", url]);
        c
    };

    #[cfg(all(unix, not(target_os = "macos")))]
    let mut cmd = {
        let mut c = Command::new("xdg-open");
        c.arg(url);
        c
    };

    cmd.spawn()
        .map_err(|e| format!("failed to launch OS browser for {url}: {e}"))?;
    Ok(())
}

/// Resolves the canonical in-app `Map Viewer`, `Drive Nav`, and `HAM RF` URLs from discovered archives.
pub fn resolve_primary_app_urls(
    port: u16,
    archives: &[ZimArchiveSummary],
) -> (Option<String>, Option<String>, Option<String>) {
    let mut map_viewer: Option<String> = None;
    let mut drive_nav: Option<String> = None;
    let mut ham_rf: Option<String> = None;
    let mut fallback_ui: Option<String> = None;

    for item in archives {
        let lower = item.archive_id.to_ascii_lowercase();
        if lower == "openmapzim_viewer" || lower.starts_with("openmapzim_viewer.") || lower.starts_with("nosignal_viewer") {
            if map_viewer.is_none() {
                map_viewer = format_content_url(port, &item.archive_id).ok();
            }
        } else if lower == "nosignal_ui_drive" || lower.starts_with("nosignal_ui_drive.") {
            if drive_nav.is_none() {
                drive_nav = format_content_url(port, &item.archive_id).ok();
            }
        } else if lower == "nosignal_ui_ham" || lower.starts_with("nosignal_ui_ham.") {
            if ham_rf.is_none() {
                ham_rf = format_content_url(port, &item.archive_id).ok();
            }
        } else if item.is_ui_pack && fallback_ui.is_none() {
            fallback_ui = format_content_url(port, &item.archive_id).ok();
        }
    }

    if map_viewer.is_none() {
        map_viewer = fallback_ui;
    }
    (map_viewer, drive_nav, ham_rf)
}

/// Picks `preferred` loopback port if free, otherwise allocates an ephemeral OS loopback port.
pub fn pick_loopback_port(preferred: u16) -> std::io::Result<u16> {
    if preferred != 0 {
        if let Ok(listener) = TcpListener::bind(("127.0.0.1", preferred)) {
            let port = listener.local_addr()?.port();
            drop(listener);
            return Ok(port);
        }
    }
    let listener = TcpListener::bind(("127.0.0.1", 0))?;
    let port = listener.local_addr()?.port();
    drop(listener);
    Ok(port)
}

fn binary_filename_for_platform() -> &'static str {
    if cfg!(windows) {
        "nosignalmesh-node.exe"
    } else {
        SIDECAR_BIN_NAME
    }
}

fn host_target_triple() -> &'static str {
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    {
        "aarch64-apple-darwin"
    }
    #[cfg(all(target_os = "macos", target_arch = "x86_64"))]
    {
        "x86_64-apple-darwin"
    }
    #[cfg(all(target_os = "linux", target_arch = "x86_64"))]
    {
        "x86_64-unknown-linux-gnu"
    }
    #[cfg(all(target_os = "linux", target_arch = "aarch64"))]
    {
        "aarch64-unknown-linux-gnu"
    }
    #[cfg(all(target_os = "windows", target_arch = "x86_64"))]
    {
        "x86_64-pc-windows-msvc"
    }
    #[cfg(all(target_os = "windows", target_arch = "aarch64"))]
    {
        "aarch64-pc-windows-msvc"
    }
    #[cfg(not(any(
        all(target_os = "macos", target_arch = "aarch64"),
        all(target_os = "macos", target_arch = "x86_64"),
        all(target_os = "linux", target_arch = "x86_64"),
        all(target_os = "linux", target_arch = "aarch64"),
        all(target_os = "windows", target_arch = "x86_64"),
        all(target_os = "windows", target_arch = "aarch64"),
    )))]
    {
        "unknown"
    }
}

fn is_usable_file(path: &Path) -> bool {
    path.is_file()
}

/// Resolves the `nosignalmesh-node` binary in deterministic priority order:
/// 1. Explicit env override (`NOSIGNALMESH_NODE_BIN`)
/// 2. Bundled sidecar next to app executable (or Tauri resource binaries dir)
/// 3. Local repo dev workspace (`rust/openmapzim-iroh/target/{<triple>/release,release,debug}/nosignalmesh-node`)
/// 4. System `$PATH`
pub fn resolve_sidecar_binary(
    env_override: Option<&Path>,
    exe_dir: Option<&Path>,
    workspace_roots: &[PathBuf],
    path_env: Option<&str>,
) -> Result<ResolvedBinary, String> {
    let bin_name = binary_filename_for_platform();
    let triple = host_target_triple();
    let suffixed_name = if cfg!(windows) {
        format!("{SIDECAR_BIN_NAME}-{triple}.exe")
    } else {
        format!("{SIDECAR_BIN_NAME}-{triple}")
    };

    if let Some(p) = env_override {
        if is_usable_file(p) {
            return Ok(ResolvedBinary {
                path: p.to_path_buf(),
                source: "env",
            });
        }
    }

    if let Some(dir) = exe_dir {
        let bundled_candidates = [
            dir.join(bin_name),
            dir.join(&suffixed_name),
            dir.join("binaries").join(bin_name),
            dir.join("binaries").join(&suffixed_name),
            dir.join("../Resources/binaries").join(bin_name),
            dir.join("../Resources/binaries").join(&suffixed_name),
        ];
        for cand in bundled_candidates {
            if is_usable_file(&cand) {
                return Ok(ResolvedBinary {
                    path: cand,
                    source: "bundled-sidecar",
                });
            }
        }
    }

    let mut seen_roots = HashSet::new();
    for root in workspace_roots {
        for ancestor in root.ancestors() {
            if !seen_roots.insert(ancestor.to_path_buf()) {
                continue;
            }
            let target_dir = ancestor.join("rust/openmapzim-iroh/target");
            let dev_candidates = [
                target_dir.join(triple).join("release").join(bin_name),
                target_dir.join("release").join(bin_name),
                target_dir.join("debug").join(bin_name),
                ancestor
                    .join("apps/desktop-tauri/src-tauri/binaries")
                    .join(&suffixed_name),
            ];
            for cand in dev_candidates {
                if is_usable_file(&cand) {
                    return Ok(ResolvedBinary {
                        path: cand,
                        source: "dev-workspace",
                    });
                }
            }
        }
    }

    if let Some(paths) = path_env {
        for dir in std::env::split_paths(paths) {
            let cand = dir.join(bin_name);
            if is_usable_file(&cand) {
                return Ok(ResolvedBinary {
                    path: cand,
                    source: "system-path",
                });
            }
        }
    }

    Err(format!(
        "could not locate {bin_name}; bundle it via scripts/stage_sidecar.sh, build rust/openmapzim-iroh, or set NOSIGNALMESH_NODE_BIN"
    ))
}

#[cfg(unix)]
static ACTIVE_SIDECAR_PID: AtomicI32 = AtomicI32::new(0);

#[cfg(unix)]
fn register_active_sidecar_pid(pid: u32) {
    if let Ok(p) = i32::try_from(pid) {
        if p > 0 {
            ACTIVE_SIDECAR_PID.store(p, Ordering::SeqCst);
        }
    }
}

#[cfg(unix)]
fn clear_active_sidecar_pid(pid: u32) {
    if let Ok(p) = i32::try_from(pid) {
        let _ = ACTIVE_SIDECAR_PID.compare_exchange(p, 0, Ordering::SeqCst, Ordering::SeqCst);
    }
}

/// RAII guard guaranteeing graceful termination and reaping of the `nosignalmesh-node` child process.
#[derive(Debug, Default)]
pub struct ShutdownGuard {
    child: Option<Child>,
}

impl ShutdownGuard {
    pub fn new(child: Child) -> Self {
        #[cfg(unix)]
        register_active_sidecar_pid(child.id());
        Self { child: Some(child) }
    }

    pub fn pid(&self) -> Option<u32> {
        self.child.as_ref().map(Child::id)
    }

    pub fn is_running(&mut self) -> bool {
        let Some(child) = self.child.as_mut() else {
            return false;
        };
        let pid = child.id();
        match child.try_wait() {
            Ok(Some(_)) => {
                #[cfg(unix)]
                clear_active_sidecar_pid(pid);
                self.child = None;
                false
            }
            Ok(None) => true,
            Err(_) => false,
        }
    }

    /// Gracefully terminates the sidecar process (SIGTERM + wait on Unix, kill + wait fallback).
    pub fn terminate(&mut self) {
        let Some(mut child) = self.child.take() else {
            return;
        };
        #[cfg(unix)]
        clear_active_sidecar_pid(child.id());
        terminate_child_process(&mut child, Duration::from_millis(GRACEFUL_SHUTDOWN_TIMEOUT_MS));
    }
}

impl Drop for ShutdownGuard {
    fn drop(&mut self) {
        self.terminate();
    }
}

#[cfg(unix)]
const SIGINT: i32 = 2;
#[cfg(unix)]
const SIGTERM: i32 = 15;
#[cfg(unix)]
const SIG_DFL: usize = 0;

#[cfg(unix)]
unsafe extern "C" {
    fn kill(pid: i32, sig: i32) -> i32;
    fn signal(sig: i32, handler: usize) -> usize;
    fn raise(sig: i32) -> i32;
}

#[cfg(unix)]
extern "C" fn handle_unix_termination_signal(sig: i32) {
    let child_pid = ACTIVE_SIDECAR_PID.swap(0, Ordering::SeqCst);
    if child_pid > 0 {
        // SAFETY: POSIX async-signal-safe `kill(2)` forwarding SIGTERM to our bundled sidecar.
        unsafe {
            let _ = kill(child_pid, SIGTERM);
        }
    }
    // SAFETY: POSIX async-signal-safe restoration and re-raise so exit status reflects `sig`.
    unsafe {
        let _ = signal(sig, SIG_DFL);
        let _ = raise(sig);
    }
}

#[cfg(unix)]
fn install_unix_signal_handlers() {
    let handler = handle_unix_termination_signal as *const () as usize;
    // SAFETY: Installs a strictly async-signal-safe handler for SIGTERM/SIGINT.
    unsafe {
        let _ = signal(SIGTERM, handler);
        let _ = signal(SIGINT, handler);
    }
}

fn terminate_child_process(child: &mut Child, grace: Duration) {
    if let Ok(Some(_)) = child.try_wait() {
        return;
    }

    #[cfg(unix)]
    {
        const SIGTERM: i32 = 15;
        let pid = child.id() as i32;
        if pid > 0 {
            // SAFETY: Standard POSIX `kill(pid, SIGTERM)` on our own child PID before reap.
            unsafe {
                let _ = kill(pid, SIGTERM);
            }
        }
        let deadline = Instant::now() + grace;
        while Instant::now() < deadline {
            match child.try_wait() {
                Ok(Some(_)) => return,
                Ok(None) => std::thread::sleep(Duration::from_millis(50)),
                Err(_) => break,
            }
        }
    }

    #[cfg(not(unix))]
    let _ = grace;

    let _ = child.kill();
    let _ = child.wait();
}

/// Minimal zero-dependency loopback-only HTTP/1.1 JSON GET helper.
pub fn probe_loopback_json(
    port: u16,
    path: &str,
    timeout: Duration,
) -> Result<(u16, serde_json::Value), String> {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream =
        TcpStream::connect_timeout(&addr, timeout).map_err(|e| format!("connect error: {e}"))?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));

    let req = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
    );
    stream
        .write_all(req.as_bytes())
        .map_err(|e| format!("write error: {e}"))?;

    let mut raw = Vec::new();
    stream
        .read_to_end(&mut raw)
        .map_err(|e| format!("read error: {e}"))?;

    let header_end = raw
        .windows(4)
        .position(|w| w == b"\r\n\r\n")
        .ok_or_else(|| "malformed HTTP response (missing header delimiter)".to_string())?;
    let header_str = String::from_utf8_lossy(&raw[..header_end]);
    let status_line = header_str
        .lines()
        .next()
        .ok_or_else(|| "empty HTTP response".to_string())?;
    let status_code = status_line
        .split_whitespace()
        .nth(1)
        .and_then(|s| s.parse::<u16>().ok())
        .ok_or_else(|| format!("unparseable HTTP status line: {status_line}"))?;

    let is_chunked = header_str.lines().any(|line| {
        let lower = line.to_ascii_lowercase();
        lower.starts_with("transfer-encoding:") && lower.contains("chunked")
    });

    let body_slice = &raw[header_end + 4..];
    let body_bytes = if is_chunked {
        decode_http_chunked(body_slice)?
    } else {
        body_slice.to_vec()
    };

    let json = serde_json::from_slice(&body_bytes)
        .map_err(|e| format!("invalid JSON from {path} (HTTP {status_code}): {e}"))?;
    Ok((status_code, json))
}

/// Best-effort loopback `POST /api/mesh/blobs/import-dir` so newly imported `.zim` archives are
/// immediately mounted in `zim_registry` and visible in `/api/catalog.json` & `Map Viewer`.
pub fn trigger_loopback_import_dir(
    port: u16,
    embed_token: &str,
    timeout: Duration,
) -> Result<u16, String> {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream =
        TcpStream::connect_timeout(&addr, timeout).map_err(|e| format!("connect error: {e}"))?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));

    let token_header = if embed_token.trim().is_empty() {
        String::new()
    } else {
        format!("X-NoSignal-Desktop-Token: {}\r\n", embed_token.trim())
    };
    let req = format!(
        "POST /api/mesh/blobs/import-dir HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{token_header}Content-Length: 0\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
    );
    stream
        .write_all(req.as_bytes())
        .map_err(|e| format!("write error: {e}"))?;

    let mut raw = Vec::new();
    let _ = stream.read_to_end(&mut raw);
    let header_str = String::from_utf8_lossy(&raw);
    let status_line = header_str
        .lines()
        .next()
        .ok_or_else(|| "empty HTTP response from import-dir".to_string())?;
    let status_code = status_line
        .split_whitespace()
        .nth(1)
        .and_then(|s| s.parse::<u16>().ok())
        .ok_or_else(|| format!("unparseable HTTP status line: {status_line}"))?;
    Ok(status_code)
}

fn decode_http_chunked(mut input: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    loop {
        let crlf = input
            .windows(2)
            .position(|w| w == b"\r\n")
            .ok_or_else(|| "truncated chunked HTTP body".to_string())?;
        let size_line = std::str::from_utf8(&input[..crlf])
            .map_err(|e| format!("invalid chunk size utf-8: {e}"))?;
        let size_hex = size_line.split(';').next().unwrap_or("").trim();
        let size = usize::from_str_radix(size_hex, 16)
            .map_err(|e| format!("invalid chunk size {size_hex:?}: {e}"))?;
        input = &input[crlf + 2..];
        if size == 0 {
            break;
        }
        if input.len() < size + 2 {
            return Err("truncated chunk payload".to_string());
        }
        out.extend_from_slice(&input[..size]);
        input = &input[size + 2..];
    }
    Ok(out)
}

/// Copies a local `.zim` archive into `zim_dir` atomically via a temporary `.importing` file.
pub fn import_zim_path_to_dir(src: &Path, zim_dir: &Path) -> Result<ImportZimResult, String> {
    if !src.is_file() {
        return Err(format!("source file does not exist: {}", src.display()));
    }
    let ext_ok = src
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| e.eq_ignore_ascii_case("zim"))
        .unwrap_or(false);
    if !ext_ok {
        return Err("only .zim archive files can be imported".to_string());
    }

    let file_name = src
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or_else(|| "invalid source filename".to_string())?;
    let mut comps = Path::new(file_name).components();
    match (comps.next(), comps.next()) {
        (Some(Component::Normal(_)), None) => {}
        _ => return Err(format!("unsafe filename rejected: {file_name:?}")),
    }

    fs::create_dir_all(zim_dir)
        .map_err(|e| format!("failed to create ZIM folder {}: {e}", zim_dir.display()))?;

    let dest = zim_dir.join(file_name);
    if let (Ok(c_src), Ok(c_dest)) = (fs::canonicalize(src), fs::canonicalize(&dest)) {
        if c_src == c_dest {
            let size = fs::metadata(&dest).map(|m| m.len()).unwrap_or(0);
            return Ok(ImportZimResult {
                cancelled: false,
                filename: Some(file_name.to_string()),
                dest_path: Some(dest.to_string_lossy().into_owned()),
                bytes_copied: size,
                already_present: true,
            });
        }
    }

    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let tmp_dest = zim_dir.join(format!(".{file_name}.{stamp}.importing"));
    let copy_res = fs::copy(src, &tmp_dest);
    let bytes = match copy_res {
        Ok(n) => n,
        Err(e) => {
            let _ = fs::remove_file(&tmp_dest);
            return Err(format!("failed to copy .zim archive: {e}"));
        }
    };

    if let Err(e) = fs::rename(&tmp_dest, &dest) {
        let _ = fs::remove_file(&tmp_dest);
        return Err(format!("failed to finalize imported .zim archive: {e}"));
    }

    Ok(ImportZimResult {
        cancelled: false,
        filename: Some(file_name.to_string()),
        dest_path: Some(dest.to_string_lossy().into_owned()),
        bytes_copied: bytes,
        already_present: false,
    })
}

fn infer_is_ui_pack_name(name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    lower == "openmapzim_viewer"
        || lower.starts_with("openmapzim_viewer.")
        || lower.starts_with("nosignal_viewer")
        || lower.starts_with("nosignal_ui_")
        || lower.contains("_ui_")
}

fn scan_zim_dir_fallback(zim_dir: &Path, port: u16) -> Vec<ZimArchiveSummary> {
    let Ok(entries) = fs::read_dir(zim_dir) else {
        return Vec::new();
    };
    let mut raw_items: Vec<(String, String, bool, Option<u64>)> = Vec::new();
    let mut primary_viewer_url: Option<String> = None;
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let is_zim = path
            .extension()
            .and_then(|e| e.to_str())
            .map(|e| e.eq_ignore_ascii_case("zim"))
            .unwrap_or(false);
        if !is_zim {
            continue;
        }
        let filename = entry.file_name().to_string_lossy().into_owned();
        let stem = path
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or(&filename)
            .to_string();
        let is_ui = infer_is_ui_pack_name(&stem);
        if is_ui && primary_viewer_url.is_none() {
            primary_viewer_url = format_content_url(port, &stem).ok();
        }
        let size_bytes = entry.metadata().ok().map(|m| m.len());
        raw_items.push((stem, filename, is_ui, size_bytes));
    }
    let mut out = Vec::with_capacity(raw_items.len());
    for (stem, filename, is_ui, size_bytes) in raw_items {
        let resolved_viewer = if is_ui {
            format_content_url(port, &stem).ok()
        } else {
            primary_viewer_url.clone()
        };
        let has_viewer = resolved_viewer.is_some();
        let viewer_url = resolved_viewer.unwrap_or_else(|| format_mesh_url(port));
        let download_url = format!("{}/downloads/{}", format_base_url(port), filename);
        out.push(ZimArchiveSummary {
            archive_id: stem.clone(),
            title: stem,
            filename,
            viewer_url,
            download_url,
            is_ui_pack: is_ui,
            has_viewer,
            size_bytes,
        });
    }
    out.sort_by(|a, b| a.filename.cmp(&b.filename));
    out
}

fn parse_catalog_archives(catalog: &serde_json::Value, port: u16) -> Vec<ZimArchiveSummary> {
    let Some(items) = catalog
        .get("archives")
        .and_then(|v| v.as_array())
        .or_else(|| catalog.get("packs").and_then(|v| v.as_array()))
        .or_else(|| catalog.get("items").and_then(|v| v.as_array()))
    else {
        return Vec::new();
    };

    let catalog_viewer_url = catalog
        .get("viewer_url")
        .and_then(|v| v.as_str())
        .and_then(|rel| validate_local_navigation_url(port, rel).ok());

    let mut out = Vec::new();
    for item in items {
        let archive_id = item
            .get("archive_id")
            .or_else(|| item.get("id"))
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        if archive_id.is_empty() {
            continue;
        }
        let filename = item
            .get("filename")
            .and_then(|v| v.as_str())
            .map(ToString::to_string)
            .unwrap_or_else(|| format!("{archive_id}.zim"));
        let title = item
            .get("title")
            .or_else(|| item.get("name"))
            .and_then(|v| v.as_str())
            .filter(|s| !s.trim().is_empty())
            .map(ToString::to_string)
            .unwrap_or_else(|| archive_id.clone());
        let is_ui_pack = item
            .get("is_ui_pack")
            .or_else(|| item.get("isUiPack"))
            .and_then(|v| v.as_bool())
            .unwrap_or_else(|| infer_is_ui_pack_name(&archive_id));
        let explicit_viewer = item
            .get("viewer_url")
            .and_then(|v| v.as_str())
            .and_then(|rel| validate_local_navigation_url(port, rel).ok())
            .or_else(|| {
                if is_ui_pack {
                    format_content_url(port, &archive_id).ok()
                } else {
                    catalog_viewer_url.clone()
                }
            });
        let has_viewer = explicit_viewer.is_some();
        let viewer_url = explicit_viewer.unwrap_or_else(|| format_mesh_url(port));
        let download_url = item
            .get("url")
            .and_then(|v| v.as_str())
            .and_then(|rel| validate_local_navigation_url(port, rel).ok())
            .unwrap_or_else(|| format!("{}/downloads/{}", format_base_url(port), filename));
        let size_bytes = item
            .get("size_bytes")
            .or_else(|| item.get("bytes"))
            .and_then(|v| v.as_u64());
        out.push(ZimArchiveSummary {
            archive_id,
            title,
            filename,
            viewer_url,
            download_url,
            is_ui_pack,
            has_viewer,
            size_bytes,
        });
    }
    out
}

struct NodeRuntime {
    guard: ShutdownGuard,
    port: u16,
    healthy: bool,
    binary_path: Option<PathBuf>,
    binary_source: Option<&'static str>,
    state_dir: PathBuf,
    zim_dir: PathBuf,
    log_path: PathBuf,
    last_error: Option<String>,
    generation: u64,
    embed_token: String,
}

#[derive(Clone)]
pub struct NodeState {
    inner: Arc<Mutex<NodeRuntime>>,
}

impl NodeState {
    fn new(data_root: PathBuf) -> Self {
        let state_dir = data_root.join("state");
        let zim_dir = data_root.join("zims");
        let log_path = data_root.join("logs").join("nosignalmesh-node.log");
        Self {
            inner: Arc::new(Mutex::new(NodeRuntime {
                guard: ShutdownGuard::default(),
                port: DEFAULT_LOOPBACK_PORT,
                healthy: false,
                binary_path: None,
                binary_source: None,
                state_dir,
                zim_dir,
                log_path,
                last_error: None,
                generation: 0,
                embed_token: String::new(),
            })),
        }
    }

    pub fn seed_bundled_starter_zims(&self, resource_dir: &Path) -> usize {
        let (zim_dir, state_dir) = {
            let rt = self.inner.lock().expect("node runtime mutex poisoned");
            (rt.zim_dir.clone(), rt.state_dir.clone())
        };
        seed_starter_zims_once(resource_dir, &zim_dir, &state_dir)
    }

    pub fn start_or_restart(&self) -> NodeStatusSnapshot {
        let (port, generation, state_dir, zim_dir) = {
            let mut rt = self.inner.lock().expect("node runtime mutex poisoned");
            rt.guard.terminate();
            rt.healthy = false;
            rt.last_error = None;
            rt.generation = rt.generation.wrapping_add(1);
            let generation = rt.generation;

            if let Err(e) = fs::create_dir_all(&rt.state_dir) {
                rt.last_error = Some(format!("failed to create state dir: {e}"));
                return snapshot_locked(&mut rt, Vec::new());
            }
            if let Err(e) = fs::create_dir_all(&rt.zim_dir) {
                rt.last_error = Some(format!("failed to create zims dir: {e}"));
                return snapshot_locked(&mut rt, Vec::new());
            }
            if let Some(parent) = rt.log_path.parent() {
                let _ = fs::create_dir_all(parent);
            }

            let preferred = std::env::var("NOSIGNALMAPS_PORT")
                .ok()
                .and_then(|v| v.parse::<u16>().ok())
                .unwrap_or(DEFAULT_LOOPBACK_PORT);
            let port = match pick_loopback_port(preferred) {
                Ok(p) => p,
                Err(e) => {
                    rt.last_error = Some(format!("failed to bind loopback port: {e}"));
                    return snapshot_locked(&mut rt, Vec::new());
                }
            };
            rt.port = port;

            let env_override = std::env::var_os("NOSIGNALMESH_NODE_BIN").map(PathBuf::from);
            let exe_dir = std::env::current_exe()
                .ok()
                .and_then(|p| p.parent().map(Path::to_path_buf));
            let mut workspace_roots = Vec::new();
            if let Ok(cwd) = std::env::current_dir() {
                workspace_roots.push(cwd);
            }
            workspace_roots.push(PathBuf::from(env!("CARGO_MANIFEST_DIR")));
            let path_env = std::env::var("PATH").ok();

            let resolved = match resolve_sidecar_binary(
                env_override.as_deref(),
                exe_dir.as_deref(),
                &workspace_roots,
                path_env.as_deref(),
            ) {
                Ok(r) => r,
                Err(err) => {
                    rt.last_error = Some(err);
                    return snapshot_locked(&mut rt, Vec::new());
                }
            };

            let cfg = SidecarConfig {
                port,
                state_dir: rt.state_dir.clone(),
                zim_dir: rt.zim_dir.clone(),
                extra_args: Vec::new(),
            };
            let args = build_sidecar_args(&cfg);
            let embed_token = generate_desktop_embed_token();
            rt.embed_token = embed_token.clone();

            let mut cmd = Command::new(&resolved.path);
            cmd.args(&args)
                .env("NOSIGNAL_DESKTOP_EMBED_TOKEN", &embed_token)
                .stdin(Stdio::null());

            if let Ok(log_file) = OpenOptions::new()
                .create(true)
                .append(true)
                .open(&rt.log_path)
            {
                if let Ok(err_file) = log_file.try_clone() {
                    cmd.stdout(Stdio::from(log_file))
                        .stderr(Stdio::from(err_file));
                } else {
                    cmd.stdout(Stdio::null()).stderr(Stdio::null());
                }
            } else {
                cmd.stdout(Stdio::null()).stderr(Stdio::null());
            }

            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                const CREATE_NO_WINDOW: u32 = 0x0800_0000;
                cmd.creation_flags(CREATE_NO_WINDOW);
            }

            match cmd.spawn() {
                Ok(child) => {
                    rt.guard = ShutdownGuard::new(child);
                    rt.binary_path = Some(resolved.path);
                    rt.binary_source = Some(resolved.source);
                }
                Err(e) => {
                    rt.last_error = Some(format!(
                        "failed to launch {}: {e}",
                        resolved.path.display()
                    ));
                    return snapshot_locked(&mut rt, Vec::new());
                }
            }

            (port, generation, rt.state_dir.clone(), rt.zim_dir.clone())
        };

        let _ = state_dir;
        let state_clone = self.clone();
        std::thread::spawn(move || {
            poll_health_until_ready(state_clone, port, generation);
        });

        let mut rt = self.inner.lock().expect("node runtime mutex poisoned");
        let archives = scan_zim_dir_fallback(&zim_dir, port);
        snapshot_locked(&mut rt, archives)
    }

    pub fn status(&self) -> NodeStatusSnapshot {
        let (port, running, zim_dir) = {
            let mut rt = self.inner.lock().expect("node runtime mutex poisoned");
            let running = rt.guard.is_running();
            if !running && rt.healthy {
                rt.healthy = false;
                if rt.last_error.is_none() {
                    rt.last_error = Some("nosignalmesh-node exited unexpectedly".to_string());
                }
            }
            (rt.port, running, rt.zim_dir.clone())
        };

        let mut live_healthy = false;
        let mut archives = Vec::new();
        if running {
            if let Ok((200, health)) =
                probe_loopback_json(port, "/api/mesh/health", Duration::from_millis(600))
            {
                live_healthy = health
                    .get("node_connected")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(true);
            }
            if live_healthy {
                if let Ok((200, catalog)) =
                    probe_loopback_json(port, "/api/catalog.json", Duration::from_millis(600))
                {
                    archives = parse_catalog_archives(&catalog, port);
                }
            }
        }
        if archives.is_empty() {
            archives = scan_zim_dir_fallback(&zim_dir, port);
        }

        let mut rt = self.inner.lock().expect("node runtime mutex poisoned");
        if running && live_healthy {
            rt.healthy = true;
            rt.last_error = None;
        }
        snapshot_locked(&mut rt, archives)
    }

    pub fn zim_dir(&self) -> PathBuf {
        self.inner
            .lock()
            .expect("node runtime mutex poisoned")
            .zim_dir
            .clone()
    }

    pub fn active_port(&self) -> u16 {
        self.inner
            .lock()
            .expect("node runtime mutex poisoned")
            .port
    }

    pub fn embed_token(&self) -> String {
        self.inner
            .lock()
            .expect("node runtime mutex poisoned")
            .embed_token
            .clone()
    }

    pub fn shutdown(&self) {
        if let Ok(mut rt) = self.inner.lock() {
            rt.guard.terminate();
            rt.healthy = false;
        }
    }
}

fn snapshot_locked(rt: &mut NodeRuntime, archives: Vec<ZimArchiveSummary>) -> NodeStatusSnapshot {
    let running = rt.guard.is_running();
    let healthy = running && rt.healthy;
    let state = if healthy {
        "running"
    } else if running {
        "starting"
    } else if rt.last_error.is_some() {
        "error"
    } else {
        "stopped"
    };

    let (map_viewer_url, drive_nav_url, ham_rf_url) = resolve_primary_app_urls(rt.port, &archives);

    NodeStatusSnapshot {
        app_version: env!("CARGO_PKG_VERSION").to_string(),
        state: state.to_string(),
        running,
        healthy,
        port: rt.port,
        pid: if running { rt.guard.pid() } else { None },
        base_url: format_base_url(rt.port),
        mesh_url: format_mesh_url_with_token(rt.port, &rt.embed_token),
        map_viewer_url,
        drive_nav_url,
        ham_rf_url,
        health_url: format_health_url(rt.port),
        catalog_url: format_catalog_url(rt.port),
        binary_path: rt
            .binary_path
            .as_ref()
            .map(|p| p.to_string_lossy().into_owned()),
        binary_source: rt.binary_source.map(ToString::to_string),
        state_dir: rt.state_dir.to_string_lossy().into_owned(),
        zim_dir: rt.zim_dir.to_string_lossy().into_owned(),
        log_path: rt.log_path.to_string_lossy().into_owned(),
        archives,
        last_error: rt.last_error.clone(),
    }
}

fn poll_health_until_ready(state: NodeState, port: u16, generation: u64) {
    let deadline = Instant::now() + Duration::from_secs(HEALTH_STARTUP_TIMEOUT_SECS);
    while Instant::now() < deadline {
        {
            let mut rt = state.inner.lock().expect("node runtime mutex poisoned");
            if rt.generation != generation {
                return;
            }
            if !rt.guard.is_running() {
                rt.healthy = false;
                if rt.last_error.is_none() {
                    rt.last_error = Some(
                        "nosignalmesh-node exited before passing /api/mesh/health (check log)"
                            .to_string(),
                    );
                }
                return;
            }
        }

        if let Ok((200, body)) =
            probe_loopback_json(port, "/api/mesh/health", Duration::from_millis(600))
        {
            let connected = body
                .get("node_connected")
                .and_then(|v| v.as_bool())
                .unwrap_or(true);
            if connected {
                let mut rt = state.inner.lock().expect("node runtime mutex poisoned");
                if rt.generation == generation {
                    rt.healthy = true;
                    rt.last_error = None;
                }
                return;
            }
        }

        std::thread::sleep(Duration::from_millis(HEALTH_POLL_INTERVAL_MS));
    }

    let mut rt = state.inner.lock().expect("node runtime mutex poisoned");
    if rt.generation == generation && !rt.healthy {
        rt.last_error = Some(format!(
            "timed out waiting for {} after {}s",
            format_health_url(port),
            HEALTH_STARTUP_TIMEOUT_SECS
        ));
    }
}

#[tauri::command]
async fn get_node_status(state: State<'_, NodeState>) -> Result<NodeStatusSnapshot, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || st.status())
        .await
        .map_err(|e| format!("status task join error: {e}"))
}

#[tauri::command]
async fn restart_node(state: State<'_, NodeState>) -> Result<NodeStatusSnapshot, String> {
    let st = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || st.start_or_restart())
        .await
        .map_err(|e| format!("restart task join error: {e}"))
}

#[tauri::command]
fn open_zim_folder(state: State<'_, NodeState>) -> Result<String, String> {
    let zim_dir = state.zim_dir();
    fs::create_dir_all(&zim_dir)
        .map_err(|e| format!("failed to create ZIM folder {}: {e}", zim_dir.display()))?;

    #[cfg(target_os = "macos")]
    let mut cmd = {
        let mut c = Command::new("open");
        c.arg(&zim_dir);
        c
    };

    #[cfg(target_os = "windows")]
    let mut cmd = {
        let mut c = Command::new("explorer");
        c.arg(&zim_dir);
        c
    };

    #[cfg(all(unix, not(target_os = "macos")))]
    let mut cmd = {
        let mut c = Command::new("xdg-open");
        c.arg(&zim_dir);
        c
    };

    cmd.spawn()
        .map_err(|e| format!("failed to open ZIM folder {}: {e}", zim_dir.display()))?;
    Ok(zim_dir.to_string_lossy().into_owned())
}

#[tauri::command]
async fn import_zim_file(
    app: AppHandle,
    state: State<'_, NodeState>,
    path: Option<String>,
) -> Result<ImportZimResult, String> {
    let zim_dir = state.zim_dir();

    let source_path = match path {
        Some(raw) if !raw.trim().is_empty() => PathBuf::from(raw.trim()),
        _ => {
            let (tx, rx) = std::sync::mpsc::channel();
            app.dialog()
                .file()
                .set_title("Import Offline .zim Archive")
                .add_filter("ZIM Archives", &["zim"])
                .pick_file(move |picked| {
                    let _ = tx.send(picked);
                });

            let picked = tauri::async_runtime::spawn_blocking(move || rx.recv())
                .await
                .map_err(|e| format!("file picker join error: {e}"))?
                .map_err(|_| "file picker channel closed".to_string())?;

            let Some(file_path) = picked else {
                return Ok(ImportZimResult {
                    cancelled: true,
                    filename: None,
                    dest_path: None,
                    bytes_copied: 0,
                    already_present: false,
                });
            };

            file_path
                .into_path()
                .map_err(|e| format!("selected file is not a local filesystem path: {e}"))?
        }
    };

    let port = state.active_port();
    let embed_token = state.embed_token();
    tauri::async_runtime::spawn_blocking(move || {
        let res = import_zim_path_to_dir(&source_path, &zim_dir)?;
        if !res.cancelled && !res.already_present {
            let _ = trigger_loopback_import_dir(port, &embed_token, Duration::from_secs(5));
        }
        Ok(res)
    })
    .await
    .map_err(|e| format!("import task join error: {e}"))?
}

#[tauri::command]
fn open_external_url(url: String) -> Result<String, String> {
    let validated = validate_external_docs_url(&url)?;
    open_os_url(&validated)?;
    Ok(validated)
}

static NEXT_VIEWER_WINDOW_ID: AtomicU64 = AtomicU64::new(1);

pub fn next_viewer_window_label() -> String {
    let seq = NEXT_VIEWER_WINDOW_ID.fetch_add(1, Ordering::Relaxed);
    format!("viewer-{seq}")
}

#[tauri::command]
fn open_viewer_window(
    app: AppHandle,
    state: State<'_, NodeState>,
    url: String,
    title: Option<String>,
) -> Result<(), String> {
    let port = state.active_port();
    let validated = validate_local_navigation_url(port, &url)?;
    let parsed = tauri::Url::parse(&validated).map_err(|e| format!("invalid URL: {e}"))?;

    let label = next_viewer_window_label();
    let window_title = title
        .filter(|t| !t.trim().is_empty())
        .unwrap_or_else(|| "NoSignalMaps Viewer".to_string());

    WebviewWindowBuilder::new(&app, label, WebviewUrl::External(parsed))
        .title(window_title)
        .inner_size(1240.0, 820.0)
        .min_inner_size(720.0, 520.0)
        .resizable(true)
        .build()
        .map_err(|e| format!("failed to open local viewer window: {e}"))?;

    Ok(())
}

pub fn run() {
    #[cfg(unix)]
    install_unix_signal_handlers();

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            let data_root = app
                .path()
                .app_data_dir()
                .unwrap_or_else(|_| std::env::temp_dir().join("nosignalmaps-desktop"));
            let node_state = NodeState::new(data_root);
            if let Ok(res_dir) = app.path().resource_dir() {
                let _ = node_state.seed_bundled_starter_zims(&res_dir);
            }
            node_state.start_or_restart();
            let nav_state = node_state.clone();
            app.manage(node_state);

            if let Some(main_cfg) = app
                .config()
                .app
                .windows
                .iter()
                .find(|w| w.label == "main")
                .cloned()
            {
                let nav_app = app.handle().clone();
                WebviewWindowBuilder::from_config(app, &main_cfg)?
                    .on_new_window(move |url, _features| {
                        let raw = url.as_str();
                        let port = nav_state.active_port();
                        if let Ok(local_url) = validate_local_navigation_url(port, raw) {
                            let _ = nav_app.emit(
                                "nosignal://open-url",
                                serde_json::json!({ "url": local_url }),
                            );
                        } else if let Ok(ext_url) = validate_external_docs_url(raw) {
                            let _ = open_os_url(&ext_url);
                        }
                        NewWindowResponse::Deny
                    })
                    .build()?;
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_node_status,
            open_zim_folder,
            import_zim_file,
            restart_node,
            open_viewer_window,
            open_external_url
        ])
        .build(tauri::generate_context!())
        .expect("error while building NoSignalMaps desktop application");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(node_state) = app_handle.try_state::<NodeState>() {
                node_state.shutdown();
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::net::TcpListener;

    fn unique_temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "nosignalmaps-desktop-test-{label}-{}-{nanos}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn sidecar_arg_builder_formats_required_flags() {
        let cfg = SidecarConfig {
            port: 18094,
            state_dir: PathBuf::from("/tmp/nsm/state"),
            zim_dir: PathBuf::from("/tmp/nsm/zims"),
            extra_args: vec!["--network-mode".to_string(), "airgapped".to_string()],
        };
        let args = build_sidecar_args(&cfg);
        assert_eq!(
            args,
            vec![
                "--listen",
                "127.0.0.1:18094",
                "--state-dir",
                "/tmp/nsm/state",
                "--zim-dir",
                "/tmp/nsm/zims",
                "--no-open",
                "--network-mode",
                "airgapped",
            ]
        );
    }

    #[test]
    fn health_and_ui_url_formatters() {
        assert_eq!(format_base_url(8094), "http://127.0.0.1:8094");
        assert_eq!(
            format_health_url(8094),
            "http://127.0.0.1:8094/api/mesh/health"
        );
        assert_eq!(format_mesh_url(8094), "http://127.0.0.1:8094/mesh/");
        assert_eq!(
            format_catalog_url(8094),
            "http://127.0.0.1:8094/api/catalog.json"
        );
        assert_eq!(
            format_content_url(8094, "yosemite_1m").unwrap(),
            "http://127.0.0.1:8094/content/yosemite_1m/index.html"
        );
        assert!(format_content_url(8094, "../escape").is_err());
        assert!(format_content_url(8094, "bad/id").is_err());
        assert!(format_content_url(8094, "   ").is_err());
    }

    #[test]
    fn local_navigation_validator_enforces_loopback_airgap() {
        assert_eq!(
            validate_local_navigation_url(8094, "/content/map/index.html").unwrap(),
            "http://127.0.0.1:8094/content/map/index.html"
        );
        assert_eq!(
            validate_local_navigation_url(8094, "http://127.0.0.1:8094/mesh/").unwrap(),
            "http://127.0.0.1:8094/mesh/"
        );
        let tok = generate_desktop_embed_token();
        assert_eq!(tok.len(), 64);
        assert!(tok.chars().all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()));
        let tokenized_mesh = format_mesh_url_with_token(8094, &tok);
        assert_eq!(
            validate_local_navigation_url(8094, &tokenized_mesh).unwrap(),
            tokenized_mesh
        );
        assert!(validate_local_navigation_url(8094, "https://example.com/").is_err());
        assert!(validate_local_navigation_url(8094, "http://127.0.0.1:9999/mesh/").is_err());
        assert!(validate_local_navigation_url(8094, "//evil.example/x").is_err());
    }

    #[test]
    fn seed_starter_zims_once_copies_first_launch_and_respects_marker() {
        let root = unique_temp_dir("starter-zims");
        let res_dir = root.join("resources");
        let starter_dir = res_dir.join("starter-zims");
        let zim_dir = root.join("zims");
        let state_dir = root.join("state");
        fs::create_dir_all(&starter_dir).unwrap();
        fs::write(starter_dir.join("openmapzim_viewer.zim"), b"ZIM_VIEWER").unwrap();
        fs::write(starter_dir.join("nosignal_ui_drive.zim"), b"ZIM_DRIVE").unwrap();
        fs::write(starter_dir.join("nosignal_ui_ham.zim"), b"ZIM_HAM").unwrap();
        fs::write(starter_dir.join("openmapzim_world_base.zim"), b"ZIM_WORLD").unwrap();
        fs::write(starter_dir.join("openmapzim_world_base.zim.idx"), b"{\"tile_count\":42}").unwrap();
        fs::write(starter_dir.join(".gitkeep"), b"").unwrap();

        // Simulate prior v2 install that already had viewer+drive+world_base -> v3 upgrades by adding nosignal_ui_ham.zim
        fs::create_dir_all(&state_dir).unwrap();
        fs::write(state_dir.join(".starter_zims_seeded_v2"), b"seeded=4\n").unwrap();

        let seeded = seed_starter_zims_once(&res_dir, &zim_dir, &state_dir);
        assert_eq!(seeded, 5);
        assert!(zim_dir.join("openmapzim_viewer.zim").is_file());
        assert!(zim_dir.join("nosignal_ui_drive.zim").is_file());
        assert!(zim_dir.join("nosignal_ui_ham.zim").is_file());
        assert!(zim_dir.join("openmapzim_world_base.zim").is_file());
        assert!(zim_dir.join("openmapzim_world_base.zim.idx").is_file());
        assert!(!zim_dir.join(".gitkeep").exists());
        assert!(state_dir
            .join(format!(
                ".starter_zims_seeded_v3_{}",
                env!("CARGO_PKG_VERSION")
            ))
            .is_file());

        // User deletes one starter pack -> second launch at same version must NOT re-seed it
        fs::remove_file(zim_dir.join("nosignal_ui_drive.zim")).unwrap();
        let seeded_again = seed_starter_zims_once(&res_dir, &zim_dir, &state_dir);
        assert_eq!(seeded_again, 0);
        assert!(!zim_dir.join("nosignal_ui_drive.zim").exists());

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn seed_starter_zims_upgrade_refreshes_stale_first_party_ui_zims_only() {
        let root = unique_temp_dir("starter-zims-upgrade");
        let res_dir = root.join("resources");
        let starter_dir = res_dir.join("starter-zims");
        let zim_dir = root.join("zims");
        let state_dir = root.join("state");
        fs::create_dir_all(&starter_dir).unwrap();
        fs::create_dir_all(&zim_dir).unwrap();
        fs::create_dir_all(&state_dir).unwrap();

        // Simulate existing v0.1.2 install on disk with stale UI ZIMs + existing world basemap + user map pack
        fs::write(state_dir.join(".starter_zims_seeded_v2"), b"seeded=4\n").unwrap();
        fs::write(zim_dir.join("openmapzim_viewer.zim"), b"OLD_V012_VIEWER").unwrap();
        fs::write(zim_dir.join("nosignal_ui_drive.zim"), b"OLD_V012_DRIVE").unwrap();
        fs::write(zim_dir.join("openmapzim_world_base.zim"), b"EXISTING_WORLD_BASE").unwrap();
        fs::write(zim_dir.join("openmapzim_world_base.zim.idx"), b"EXISTING_WORLD_IDX").unwrap();
        fs::write(zim_dir.join("user_custom_pack.zim"), b"USER_CUSTOM_DATA").unwrap();

        // Bundled v0.1.3 resources have updated viewer + drive + brand-new ham + bundled world_base
        fs::write(starter_dir.join("openmapzim_viewer.zim"), b"NEW_V013_VIEWER_WITH_3D_GUARD").unwrap();
        fs::write(starter_dir.join("nosignal_ui_drive.zim"), b"NEW_V013_DRIVE_WITH_STORE_CTA").unwrap();
        fs::write(starter_dir.join("nosignal_ui_ham.zim"), b"NEW_V013_HAM_3D_FRESNEL").unwrap();
        fs::write(starter_dir.join("openmapzim_world_base.zim"), b"BUNDLED_WORLD_BASE_DIFFERENT").unwrap();
        fs::write(starter_dir.join("openmapzim_world_base.zim.idx"), b"BUNDLED_WORLD_IDX_DIFFERENT").unwrap();

        // Upgrading to 0.1.3 refreshes stale viewer + drive and adds ham (3 files), leaving world_base & user pack untouched!
        let updated = seed_starter_zims_for_version(&res_dir, &zim_dir, &state_dir, "0.1.3");
        assert_eq!(updated, 3);
        assert_eq!(
            fs::read(zim_dir.join("openmapzim_viewer.zim")).unwrap(),
            b"NEW_V013_VIEWER_WITH_3D_GUARD"
        );
        assert_eq!(
            fs::read(zim_dir.join("nosignal_ui_drive.zim")).unwrap(),
            b"NEW_V013_DRIVE_WITH_STORE_CTA"
        );
        assert_eq!(
            fs::read(zim_dir.join("nosignal_ui_ham.zim")).unwrap(),
            b"NEW_V013_HAM_3D_FRESNEL"
        );
        assert_eq!(
            fs::read(zim_dir.join("openmapzim_world_base.zim")).unwrap(),
            b"EXISTING_WORLD_BASE"
        );
        assert_eq!(
            fs::read(zim_dir.join("user_custom_pack.zim")).unwrap(),
            b"USER_CUSTOM_DATA"
        );
        assert!(state_dir.join(".starter_zims_seeded_v3_0.1.3").is_file());

        // Same version re-launch is a no-op and respects user deletions
        fs::remove_file(zim_dir.join("nosignal_ui_ham.zim")).unwrap();
        assert_eq!(
            seed_starter_zims_for_version(&res_dir, &zim_dir, &state_dir, "0.1.3"),
            0
        );
        assert!(!zim_dir.join("nosignal_ui_ham.zim").exists());

        // Subsequent version bump (0.1.4) refreshes modified viewer only (drive already matches -> skipped)
        fs::write(starter_dir.join("openmapzim_viewer.zim"), b"NEW_V014_VIEWER").unwrap();
        let v014_updates = seed_starter_zims_for_version(&res_dir, &zim_dir, &state_dir, "0.1.4");
        assert_eq!(v014_updates, 2); // refreshed viewer + restored ham
        assert_eq!(
            fs::read(zim_dir.join("openmapzim_viewer.zim")).unwrap(),
            b"NEW_V014_VIEWER"
        );

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn pick_loopback_port_falls_back_to_ephemeral_when_busy() {
        let occupied = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let busy_port = occupied.local_addr().unwrap().port();
        let picked = pick_loopback_port(busy_port).unwrap();
        assert_ne!(picked, 0);
        assert_ne!(picked, busy_port);
        drop(occupied);
    }

    #[test]
    fn graceful_shutdown_guard_terminates_and_reaps_child() {
        #[cfg(unix)]
        let child = Command::new("sleep")
            .arg("30")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("spawn sleep child");

        #[cfg(windows)]
        let child = Command::new("cmd")
            .args(["/C", "ping -n 30 127.0.0.1 >nul"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("spawn windows wait child");

        let mut guard = ShutdownGuard::new(child);
        assert!(guard.pid().is_some());
        assert!(guard.is_running());

        guard.terminate();
        assert!(guard.pid().is_none());
        assert!(!guard.is_running());
    }

    #[test]
    fn probe_loopback_json_handles_standard_and_chunked_responses() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();

        let server = std::thread::spawn(move || {
            // Request 1: Content-Length response
            if let Ok((mut s, _)) = listener.accept() {
                let mut buf = [0u8; 512];
                let _ = s.read(&mut buf);
                let body = r#"{"node_connected":true,"version":"0.1.0"}"#;
                let resp = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                );
                let _ = s.write_all(resp.as_bytes());
            }
            // Request 2: Chunked response
            if let Ok((mut s, _)) = listener.accept() {
                let mut buf = [0u8; 512];
                let _ = s.read(&mut buf);
                let body = r#"{"archive_count":1,"archives":[{"archive_id":"demo"}]}"#;
                let resp = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n{:x}\r\n{}\r\n0\r\n\r\n",
                    body.len(),
                    body
                );
                let _ = s.write_all(resp.as_bytes());
            }
        });

        let (code1, json1) =
            probe_loopback_json(port, "/api/mesh/health", Duration::from_secs(2)).unwrap();
        assert_eq!(code1, 200);
        assert_eq!(json1["node_connected"], true);

        let (code2, json2) =
            probe_loopback_json(port, "/api/catalog.json", Duration::from_secs(2)).unwrap();
        assert_eq!(code2, 200);
        assert_eq!(json2["archive_count"], 1);
        assert_eq!(json2["archives"][0]["archive_id"], "demo");

        server.join().unwrap();
    }

    #[test]
    fn import_zim_path_validates_extension_and_copies_atomically() {
        let tmp = unique_temp_dir("zim-import");
        let src_dir = tmp.join("src");
        let zim_dir = tmp.join("zims");
        fs::create_dir_all(&src_dir).unwrap();

        let bad_file = src_dir.join("notes.txt");
        fs::write(&bad_file, b"not a zim").unwrap();
        assert!(import_zim_path_to_dir(&bad_file, &zim_dir).is_err());

        let good_file = src_dir.join("yosemite_demo.zim");
        fs::write(&good_file, b"ZIM\x04demo-payload").unwrap();
        let res = import_zim_path_to_dir(&good_file, &zim_dir).unwrap();
        assert!(!res.cancelled);
        assert!(!res.already_present);
        assert_eq!(res.filename.as_deref(), Some("yosemite_demo.zim"));
        assert_eq!(res.bytes_copied, 16);
        assert!(zim_dir.join("yosemite_demo.zim").is_file());

        // Re-importing the destination path itself is a clean no-op.
        let same = import_zim_path_to_dir(&zim_dir.join("yosemite_demo.zim"), &zim_dir).unwrap();
        assert!(same.already_present);

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn resolve_sidecar_binary_prefers_env_then_bundled_then_workspace() {
        let tmp = unique_temp_dir("resolve-bin");
        let bin_name = binary_filename_for_platform();

        let env_bin = tmp.join("env").join(bin_name);
        let exe_dir = tmp.join("bundle");
        let bundled_bin = exe_dir.join(bin_name);
        let ws_root = tmp.join("repo");
        let ws_bin = ws_root
            .join("rust/openmapzim-iroh/target/release")
            .join(bin_name);

        for f in [&env_bin, &bundled_bin, &ws_bin] {
            fs::create_dir_all(f.parent().unwrap()).unwrap();
            fs::write(f, b"fake-binary").unwrap();
        }

        let r1 = resolve_sidecar_binary(
            Some(&env_bin),
            Some(&exe_dir),
            std::slice::from_ref(&ws_root),
            None,
        )
        .unwrap();
        assert_eq!(r1.source, "env");

        let r2 = resolve_sidecar_binary(
            None,
            Some(&exe_dir),
            std::slice::from_ref(&ws_root),
            None,
        )
        .unwrap();
        assert_eq!(r2.source, "bundled-sidecar");

        let r3 = resolve_sidecar_binary(None, None, std::slice::from_ref(&ws_root), None).unwrap();
        assert_eq!(r3.source, "dev-workspace");

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn parse_catalog_archives_avoids_404_viewer_url_for_data_only_packs() {
        // Without a viewer UI pack installed, data-only packs must have has_viewer=false
        // and fall back cleanly to /mesh/ instead of a dead /content/<data>/index.html 404.
        let data_only_catalog = serde_json::json!({
            "viewer_url": null,
            "archives": [
                {
                    "archive_id": "terrazim_us-ut-zion",
                    "filename": "terrazim_us-ut-zion.zim",
                    "title": "Zion Terrain",
                    "is_ui_pack": false,
                    "viewer_url": null,
                    "url": "/downloads/terrazim_us-ut-zion.zim",
                    "size_bytes": 21000000
                }
            ]
        });
        let parsed = parse_catalog_archives(&data_only_catalog, 8094);
        assert_eq!(parsed.len(), 1);
        assert!(!parsed[0].is_ui_pack);
        assert!(!parsed[0].has_viewer);
        assert_eq!(parsed[0].viewer_url, "http://127.0.0.1:8094/mesh/");
        assert_eq!(
            parsed[0].download_url,
            "http://127.0.0.1:8094/downloads/terrazim_us-ut-zion.zim"
        );

        // When a viewer UI pack IS installed, data packs inherit the catalog's primary viewer_url.
        let with_viewer_catalog = serde_json::json!({
            "viewer_url": "/content/openmapzim_viewer/index.html",
            "archives": [
                {
                    "archive_id": "terrazim_us-ut-zion",
                    "filename": "terrazim_us-ut-zion.zim",
                    "title": "Zion Terrain",
                    "is_ui_pack": false,
                    "viewer_url": "/content/openmapzim_viewer/index.html",
                    "size_bytes": 21000000
                }
            ]
        });
        let parsed2 = parse_catalog_archives(&with_viewer_catalog, 8094);
        assert_eq!(parsed2.len(), 1);
        assert!(parsed2[0].has_viewer);
        assert_eq!(
            parsed2[0].viewer_url,
            "http://127.0.0.1:8094/content/openmapzim_viewer/index.html"
        );
    }

    #[test]
    fn viewer_window_labels_are_strictly_unique() {
        let a = next_viewer_window_label();
        let b = next_viewer_window_label();
        assert_ne!(a, b);
        assert!(a.starts_with("viewer-"));
        assert!(b.starts_with("viewer-"));
    }

    #[test]
    fn external_docs_url_validator_enforces_strict_allowlist() {
        assert_eq!(
            validate_external_docs_url("https://github.com/nosignal-org/nosignalmaps/releases")
                .unwrap(),
            "https://github.com/nosignal-org/nosignalmaps/releases"
        );
        assert_eq!(
            validate_external_docs_url("https://nosignalmaps.com/docs").unwrap(),
            "https://nosignalmaps.com/docs"
        );
        assert!(validate_external_docs_url("http://nosignalmaps.com/").is_err());
        assert!(validate_external_docs_url("https://evil.example/nosignalmaps.com").is_err());
        assert!(validate_external_docs_url("https://nosignalmaps.com.evil.test/").is_err());
        assert!(validate_external_docs_url("https://github.com/other-org/repo").is_err());
        assert!(validate_external_docs_url("javascript:alert(1)").is_err());
    }

    #[test]
    fn resolve_primary_app_urls_distinguishes_map_viewer_and_drive_nav() {
        let catalog = serde_json::json!({
            "viewer_url": "/content/openmapzim_viewer/index.html",
            "archives": [
                {
                    "archive_id": "openmapzim_world_base",
                    "filename": "openmapzim_world_base.zim",
                    "title": "World Basemap",
                    "is_ui_pack": false,
                    "viewer_url": "/content/openmapzim_viewer/index.html"
                },
                {
                    "archive_id": "nosignal_ui_drive",
                    "filename": "nosignal_ui_drive.zim",
                    "title": "Drive Navigation",
                    "is_ui_pack": true,
                    "viewer_url": "/content/nosignal_ui_drive/index.html"
                },
                {
                    "archive_id": "nosignal_ui_ham",
                    "filename": "nosignal_ui_ham.zim",
                    "title": "HAM RF 3D Fresnel",
                    "is_ui_pack": true,
                    "viewer_url": "/content/nosignal_ui_ham/index.html"
                },
                {
                    "archive_id": "openmapzim_viewer",
                    "filename": "openmapzim_viewer.zim",
                    "title": "Offline Map Viewer",
                    "is_ui_pack": true,
                    "viewer_url": "/content/openmapzim_viewer/index.html"
                }
            ]
        });
        let archives = parse_catalog_archives(&catalog, 8094);
        let (map_url, drive_url, ham_url) = resolve_primary_app_urls(8094, &archives);
        assert_eq!(
            map_url.as_deref(),
            Some("http://127.0.0.1:8094/content/openmapzim_viewer/index.html")
        );
        assert_eq!(
            drive_url.as_deref(),
            Some("http://127.0.0.1:8094/content/nosignal_ui_drive/index.html")
        );
        assert_eq!(
            ham_url.as_deref(),
            Some("http://127.0.0.1:8094/content/nosignal_ui_ham/index.html")
        );
        assert_eq!(
            validate_local_navigation_url(8094, "http://localhost:8094/mesh/").unwrap(),
            "http://127.0.0.1:8094/mesh/"
        );
    }

    #[test]
    fn trigger_loopback_import_dir_sends_post_with_desktop_token() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let handle = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut buf = [0u8; 1024];
            let n = stream.read(&mut buf).unwrap();
            let req = String::from_utf8_lossy(&buf[..n]).to_string();
            let resp = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 15\r\nConnection: close\r\n\r\n{\"status\":\"ok\"}";
            stream.write_all(resp.as_bytes()).unwrap();
            req
        });

        let code = trigger_loopback_import_dir(port, "deadbeef1234", Duration::from_secs(2))
            .unwrap();
        let req = handle.join().unwrap();
        assert_eq!(code, 200);
        assert!(req.starts_with("POST /api/mesh/blobs/import-dir HTTP/1.1\r\n"));
        assert!(req.contains("X-NoSignal-Desktop-Token: deadbeef1234\r\n"));
    }
}
