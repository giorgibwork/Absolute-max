use axum::{
    extract::{Path as AxumPath, Request, State},
    http::StatusCode,
    middleware::{self, Next},
    response::{
        sse::{Event, KeepAlive, Sse},
        Html, IntoResponse, Response,
    },
    routing::{get, post},
    Json, Router,
};
use futures_util::stream::Stream;
use rusqlite::{params, Connection};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    convert::Infallible,
    env,
    io::{Read, Write},
    net::SocketAddr,
    path::{Path, PathBuf},
    process::Stdio,
    sync::{Arc, Mutex},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tokio::{
    net::TcpStream,
    process::Command,
    sync::{broadcast, RwLock},
    time::timeout,
};
use tokio_stream::{wrappers::BroadcastStream, StreamExt};

const DEFAULT_HOST: &str = "127.0.0.1";
const DEFAULT_PORT: u16 = 4444;

const FALLBACK_HTML: &str = r#"<!doctype html><html><body style="background:#09090b;color:#fafafa;font-family:system-ui;padding:20px">
<h3>OMEGA Daemon (Rust) — Control Plane</h3>
<p>Endpoints: <code>/api/health</code>, <code>/api/status</code>, <code>/api/providers</code>, <code>/api/threads</code>, <code>/api/diff</code>, <code>/api/git/commit</code>, <code>/api/terminal</code>, <code>/api/run</code>, <code>/api/think</code>, <code>/api/persistent</code>, <code>/api/sse</code>.</p>
</body></html>"#;

#[derive(Clone, Debug, Serialize)]
struct ServiceStatus {
    name: &'static str,
    port: u16,
    up: bool,
    enabled: bool,
    circuit_open: bool,
    latency_ms: u64,
    restarts: u64,
    fail_count: u32,
}

struct WatchedService {
    name: &'static str,
    port: u16,
    start_cmd: &'static str,
    fail_count: u32,
    restarts: u64,
    next_try: Option<Instant>,
}

fn default_watched() -> Vec<WatchedService> {
    vec![
        WatchedService {
            name: "omega-llm",
            port: 8080,
            start_cmd: "omega-llm start >/dev/null 2>&1",
            fail_count: 0,
            restarts: 0,
            next_try: None,
        },
        WatchedService {
            name: "searxng",
            port: 8888,
            start_cmd: "searxng-start >/dev/null 2>&1",
            fail_count: 0,
            restarts: 0,
            next_try: None,
        },
        WatchedService {
            name: "1mcp",
            port: 3050,
            start_cmd: "command -v 1mcp >/dev/null && [ -f \"$HOME/.config/1mcp/mcp.json\" ] && nohup 1mcp serve --config \"$HOME/.config/1mcp/mcp.json\" --config-dir \"$HOME/.config/1mcp\" --host 127.0.0.1 --port 3050 --enable-lazy-loading >> \"$HOME/.antigem/logs/1mcp.log\" 2>&1 </dev/null &",
            fail_count: 0,
            restarts: 0,
            next_try: None,
        },
        WatchedService {
            name: "mcp-bridge",
            port: 8765,
            start_cmd: "[ -x \"$HOME/start_mcp_bridge.sh\" ] && nohup \"$HOME/start_mcp_bridge.sh\" >> \"$HOME/antigem_mcp.log\" 2>&1 </dev/null &",
            fail_count: 0,
            restarts: 0,
            next_try: None,
        },
        WatchedService {
            name: "scrapling",
            port: 4445,
            start_cmd: "PREFIX=${PREFIX:-/data/user/0/ai.antigem/files/usr}; LD_LIBRARY_PATH=\"$PREFIX/lib:${LD_LIBRARY_PATH:-}\" SSL_CERT_FILE=\"$PREFIX/etc/tls/cert.pem\" nohup \"$PREFIX/bin/python3\" \"$HOME/projects/Absolute-max/omega_core/scrapling_daemon.py\" >> \"$HOME/.antigem/logs/scrapling_daemon.log\" 2>&1 </dev/null &",
            fail_count: 0,
            restarts: 0,
            next_try: None,
        },
    ]
}

async fn spawn_detached(cmd: &str) {
    let shell = if Path::new("/data/user/0/ai.antigem/files/usr/bin/sh").exists() {
        "/data/user/0/ai.antigem/files/usr/bin/sh"
    } else if Path::new("/system/bin/sh").exists() {
        "/system/bin/sh"
    } else {
        "sh"
    };
    let _ = Command::new(shell)
        .arg("-c")
        .arg(format!("nohup sh -c '{cmd}' >/dev/null 2>&1 </dev/null &"))
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
}

struct AppState {
    workspace: PathBuf,
    db_path: PathBuf,
    auth_token: String,
    db: Mutex<Connection>,
    git_lock: tokio::sync::Mutex<()>,
    services: RwLock<Vec<ServiceStatus>>,
    watched: tokio::sync::Mutex<Vec<WatchedService>>,
    started_at: Instant,
    sse_tx: broadcast::Sender<String>,
}

fn now_epoch_f64() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn home_dir() -> PathBuf {
    env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

fn generate_token() -> String {
    let mut bytes = [0u8; 32];
    if let Ok(mut random) = std::fs::File::open("/dev/urandom") {
        if random.read_exact(&mut bytes).is_ok() {
            return bytes.iter().map(|b| format!("{:02x}", b)).collect();
        }
    }
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    format!("{:016x}{:016x}", nanos, std::process::id())
}

fn token_file_path() -> PathBuf {
    env::var("OMEGA_DAEMON_TOKEN_FILE")
        .map(PathBuf::from)
        .unwrap_or_else(|_| home_dir().join(".antigem/state/omega_daemon_token"))
}

fn load_or_create_token() -> String {
    if let Ok(token) = env::var("OMEGA_DAEMON_TOKEN") {
        if !token.trim().is_empty() {
            return token.trim().to_string();
        }
    }
    let path = token_file_path();
    if let Ok(existing) = std::fs::read_to_string(&path) {
        let existing = existing.trim();
        if !existing.is_empty() {
            return existing.to_string();
        }
    }
    let token = generate_token();
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).expect("failed to create daemon token directory");
    }
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(&path).expect("failed to open daemon token file");
    file.write_all(token.as_bytes()).expect("failed to write daemon token file");
    token
}

async fn auth_middleware(
    State(state): State<Arc<AppState>>,
    request: Request,
    next: Next,
) -> Response {
    if request.uri().path().starts_with("/api/") {
        let authorized = request
            .headers()
            .get("authorization")
            .and_then(|value| value.to_str().ok())
            .and_then(|value| value.strip_prefix("Bearer "))
            .map(|token| token == state.auth_token)
            .unwrap_or(false);
        if !authorized {
            return StatusCode::UNAUTHORIZED.into_response();
        }
    }
    next.run(request).await
}

fn open_db(db_path: &Path) -> rusqlite::Result<Connection> {
    if let Some(parent) = db_path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let con = Connection::open(db_path)?;
    con.busy_timeout(Duration::from_secs(5))?;
    let _ = con.pragma_update(None, "journal_mode", "WAL");
    let _ = con.pragma_update(None, "synchronous", "NORMAL");
    con.execute(
        "CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL, ts REAL NOT NULL)",
        [],
    )?;
    con.execute(
        "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL, role TEXT, payload TEXT, ts REAL NOT NULL)",
        [],
    )?;
    con.execute(
        "CREATE TABLE IF NOT EXISTS incidents (id INTEGER PRIMARY KEY AUTOINCREMENT, sig TEXT UNIQUE NOT NULL, detail TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 1, last_ts REAL NOT NULL, status TEXT NOT NULL DEFAULT 'open')",
        [],
    )?;
    Ok(con)
}

fn organism_db_path() -> PathBuf {
    if let Ok(base) = env::var("OMEGA_HOME") {
        let path = PathBuf::from(base);
        if path.is_dir() {
            return path.join("state/organism.db");
        }
    }
    home_dir().join(".antigem/state/organism.db")
}

fn open_organism_db() -> rusqlite::Result<Connection> {
    let path = organism_db_path();
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)
            .map_err(|error| rusqlite::Error::ToSqlConversionFailure(Box::new(error)))?;
    }
    let con = Connection::open(path)?;
    con.busy_timeout(Duration::from_secs(5))?;
    con.pragma_update(None, "journal_mode", "WAL")?;
    con.pragma_update(None, "synchronous", "NORMAL")?;
    con.execute_batch(
        "CREATE TABLE IF NOT EXISTS organism_events (\n            event_id TEXT PRIMARY KEY,\n            run_id TEXT NOT NULL,\n            ts INTEGER NOT NULL,\n            kind TEXT NOT NULL,\n            signal_key TEXT NOT NULL,\n            payload TEXT NOT NULL\n        );\n        CREATE TABLE IF NOT EXISTS organism_state (\n            signal_key TEXT PRIMARY KEY,\n            wins INTEGER NOT NULL DEFAULT 0,\n            failures INTEGER NOT NULL DEFAULT 0,\n            last_outcome TEXT NOT NULL DEFAULT '',\n            last_metric REAL NOT NULL DEFAULT 0,\n            updated_at INTEGER NOT NULL\n        );",
    )?;
    Ok(con)
}

async fn api_organism_state() -> Response {
    let con = match open_organism_db() {
        Ok(con) => con,
        Err(_) => {
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({"ok": false, "error": "organism_state_unavailable"})),
            )
                .into_response()
        }
    };
    let result = (|| -> rusqlite::Result<Vec<Value>> {
        let mut stmt = con.prepare(
            "SELECT signal_key, wins, failures, last_outcome, last_metric, updated_at FROM organism_state ORDER BY updated_at DESC",
        )?;
        let rows = stmt
            .query_map([], |row| {
                Ok(json!({
                    "signal_key": row.get::<_, String>(0)?,
                    "wins": row.get::<_, i64>(1)?,
                    "failures": row.get::<_, i64>(2)?,
                    "last_outcome": row.get::<_, String>(3)?,
                    "last_metric": row.get::<_, f64>(4)?,
                    "updated_at": row.get::<_, i64>(5)?,
                }))
            })?
            .collect::<rusqlite::Result<Vec<Value>>>()?;
        Ok(rows)
    })();
    match result {
        Ok(rows) => (StatusCode::OK, Json(json!({"ok": true, "state": rows}))).into_response(),
        Err(_) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"ok": false, "error": "organism_state_read_failed"})),
        )
            .into_response(),
    }
}

async fn api_organism_outcome(Json(body): Json<Value>) -> Response {
    let signal_key = body
        .get("signal_key")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();
    let outcome = body
        .get("outcome")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();
    let run_id = body
        .get("run_id")
        .and_then(Value::as_str)
        .unwrap_or("native")
        .trim()
        .to_string();
    let payload = body.get("payload").cloned().unwrap_or_else(|| json!({}));
    if signal_key.is_empty()
        || signal_key.len() > 500
        || run_id.is_empty()
        || run_id.len() > 100
        || !matches!(outcome.as_str(), "win" | "failure" | "blocked")
        || !payload.is_object()
    {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": "invalid_organism_outcome"})),
        )
            .into_response();
    }
    let metric = body.get("metric").and_then(Value::as_f64).unwrap_or(0.0);
    let mut con = match open_organism_db() {
        Ok(con) => con,
        Err(_) => {
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({"ok": false, "error": "organism_state_unavailable"})),
            )
                .into_response()
        }
    };
    let transaction = match con.transaction() {
        Ok(transaction) => transaction,
        Err(_) => {
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({"ok": false, "error": "organism_state_write_failed"})),
            )
                .into_response()
        }
    };
    let event_id = format!(
        "native-{}-{}",
        std::process::id(),
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|duration| duration.as_nanos())
            .unwrap_or(0)
    );
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs() as i64)
        .unwrap_or(0);
    let (wins, failures) = if outcome == "win" { (1, 0) } else { (0, 1) };
    let write = (|| -> rusqlite::Result<()> {
        transaction.execute(
            "INSERT INTO organism_events(event_id, run_id, ts, kind, signal_key, payload) VALUES (?1, ?2, ?3, 'outcome', ?4, ?5)",
            params![event_id, run_id, now, signal_key, payload.to_string()],
        )?;
        transaction.execute(
            "INSERT INTO organism_state(signal_key, wins, failures, last_outcome, last_metric, updated_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6)\n            ON CONFLICT(signal_key) DO UPDATE SET wins=wins+excluded.wins, failures=failures+excluded.failures, last_outcome=excluded.last_outcome, last_metric=excluded.last_metric, updated_at=excluded.updated_at",
            params![signal_key, wins, failures, outcome, metric, now],
        )?;
        Ok(())
    })();
    match write {
        Ok(()) => match transaction.commit() {
            Ok(()) => (
                StatusCode::OK,
                Json(json!({"ok": true, "signal_key": signal_key, "outcome": outcome})),
            )
                .into_response(),
            Err(_) => (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({"ok": false, "error": "organism_state_commit_failed"})),
            )
                .into_response(),
        },
        Err(_) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"ok": false, "error": "organism_state_write_failed"})),
        )
            .into_response(),
    }
}

fn get_meta(state: &AppState, key: &str, default: Value) -> Value {
    let Ok(con) = state.db.lock() else {
        return default;
    };
    let mut stmt = match con.prepare("SELECT v FROM meta WHERE k = ?1") {
        Ok(s) => s,
        Err(_) => return default,
    };
    match stmt.query_row(params![key], |row| row.get::<_, String>(0)) {
        Ok(raw) => serde_json::from_str(&raw).unwrap_or(default),
        Err(_) => default,
    }
}

fn set_meta(state: &AppState, key: &str, val: &Value) -> Result<(), String> {
    let con = state.db.lock().map_err(|e| e.to_string())?;
    let raw = serde_json::to_string(val).map_err(|e| e.to_string())?;
    con.execute(
        "INSERT OR REPLACE INTO meta (k, v, ts) VALUES (?1, ?2, ?3)",
        params![key, raw, now_epoch_f64()],
    )
    .map_err(|e| e.to_string())?;
    Ok(())
}

fn is_forbidden_shell(cmd: &str) -> bool {
    if cmd.contains("/tmp/") || cmd.contains(" /tmp") {
        return true;
    }
    let banned = ["su", "sudo", "adb", "rish", "axsh", "pkg", "apt", "apt-get"];
    for segment in cmd.split(|c| matches!(c, ';' | '&' | '|' | '\n')) {
        let mut tokens = segment.split_whitespace();
        if let Some(first) = tokens.next() {
            if banned.contains(&first) {
                return true;
            }
        }
    }
    false
}

async fn run_git(workspace: &Path, args: &[&str]) -> (i32, String, String) {
    let out = timeout(
        Duration::from_secs(8),
        Command::new("git")
            .args(args)
            .current_dir(workspace)
            .stdin(Stdio::null())
            .output(),
    )
    .await;
    match out {
        Ok(Ok(o)) => (
            o.status.code().unwrap_or(1),
            String::from_utf8_lossy(&o.stdout).trim().to_string(),
            String::from_utf8_lossy(&o.stderr).trim().to_string(),
        ),
        Ok(Err(e)) => (1, String::new(), e.to_string()),
        Err(_) => (124, String::new(), "git_timeout_8s".to_string()),
    }
}

async fn git_diff_summary(state: &AppState) -> Value {
    let workspace = state.workspace.clone();
    let (_, branch, _) = run_git(&workspace, &["rev-parse", "--abbrev-ref", "HEAD"]).await;
    let (_, wt_list, _) = run_git(&workspace, &["worktree", "list", "--porcelain"]).await;
    let wt_count = wt_list
        .lines()
        .filter(|ln| ln.starts_with("worktree "))
        .count()
        .max(1);
    let (_, numstat, _) = run_git(&workspace, &["diff", "--numstat"]).await;
    let (_, status_raw, _) = run_git(&workspace, &["status", "--short"]).await;

    let mut added: u64 = 0;
    let mut deleted: u64 = 0;
    let mut files: Vec<Value> = Vec::new();
    for ln in numstat.lines() {
        let parts: Vec<&str> = ln.split('\t').collect();
        if parts.len() >= 3 {
            let a = parts[0].parse::<u64>().unwrap_or(0);
            let d = parts[1].parse::<u64>().unwrap_or(0);
            added += a;
            deleted += d;
            if files.len() < 40 {
                files.push(json!({"path": parts[2], "added": a, "deleted": d}));
            }
        }
    }
    let changed_files = status_raw.lines().filter(|l| !l.trim().is_empty()).count();
    let status_short: String = status_raw.chars().take(4000).collect();

    json!({
        "repo": workspace.file_name().and_then(|s| s.to_str()).unwrap_or("Absolute-max"),
        "branch": if branch.is_empty() { "main" } else { &branch },
        "worktrees": wt_count,
        "changed_files": changed_files,
        "added": added,
        "deleted": deleted,
        "files": files,
        "status_short": status_short,
    })
}


fn read_proc_kv_kb(path: &str, key: &str) -> Option<u64> {
    let raw = std::fs::read_to_string(path).ok()?;
    for line in raw.lines() {
        if let Some(rest) = line.strip_prefix(key) {
            return rest
                .trim()
                .trim_start_matches(':')
                .split_whitespace()
                .next()
                .and_then(|n| n.parse::<u64>().ok());
        }
    }
    None
}

fn is_service_enabled(state: &AppState, name: &str) -> bool {
    get_meta(state, &format!("service_enabled:{name}"), Value::Bool(true))
        .as_bool()
        .unwrap_or(true)
}


fn record_incident(state: &AppState, sig: &str, detail: &str) {
    if let Ok(con) = state.db.lock() {
        let _ = con.execute(
            "INSERT INTO incidents (sig, detail, count, last_ts, status) VALUES (?1, ?2, 1, ?3, 'open')              ON CONFLICT(sig) DO UPDATE SET count = count + 1, detail = excluded.detail, last_ts = excluded.last_ts, status = 'open'",
            params![sig, detail, now_epoch_f64()],
        );
    }
}

fn resolve_incident(state: &AppState, sig: &str) {
    if let Ok(con) = state.db.lock() {
        let _ = con.execute(
            "UPDATE incidents SET status = 'resolved', last_ts = ?2 WHERE sig = ?1",
            params![sig, now_epoch_f64()],
        );
    }
}

async fn probe_tcp(name: &'static str, port: u16, enabled: bool, restarts: u64, fail_count: u32) -> ServiceStatus {
    let t0 = Instant::now();
    let addr = format!("127.0.0.1:{port}");
    let up = matches!(
        timeout(Duration::from_millis(350), TcpStream::connect(&addr)).await,
        Ok(Ok(_))
    );
    ServiceStatus {
        name,
        port,
        up,
        enabled,
        circuit_open: fail_count >= 5 && !up,
        latency_ms: t0.elapsed().as_millis() as u64,
        restarts,
        fail_count,
    }
}

async fn collect_and_heal(watched: &mut [WatchedService], enabled_flags: &[bool], auto_restart: bool, force_now: bool) -> Vec<ServiceStatus> {
    let now = Instant::now();
    let mut out = Vec::with_capacity(watched.len());
    for (idx, svc) in watched.iter_mut().enumerate() {
        let enabled = enabled_flags.get(idx).copied().unwrap_or(true);
        let mut status = probe_tcp(svc.name, svc.port, enabled, svc.restarts, svc.fail_count).await;
        if status.up {
            if svc.fail_count > 0 {
                eprintln!("[omega-daemon] {}:{} RECOVERED (restarts={})", svc.name, svc.port, svc.restarts);
            }
            svc.fail_count = 0;
            svc.next_try = None;
            status.fail_count = 0;
        } else if enabled && (auto_restart || force_now) {
            if force_now && svc.fail_count >= 5 {
                svc.fail_count = 0;
                svc.next_try = None;
            }
            let due = (force_now || svc.next_try.map(|t| now >= t).unwrap_or(true)) && svc.fail_count < 5;
            if due {
                let shift = svc.fail_count.min(4);
                let backoff_s = 5u64 << shift;
                eprintln!("[omega-daemon] {}:{} DOWN -> respawning (backoff={}s)", svc.name, svc.port, backoff_s);
                spawn_detached(svc.start_cmd).await;
                svc.fail_count = svc.fail_count.saturating_add(1);
                svc.restarts = svc.restarts.saturating_add(1);
                svc.next_try = Some(now + Duration::from_secs(backoff_s));
                status.fail_count = svc.fail_count;
                status.restarts = svc.restarts;
            }
        }
        out.push(status);
    }
    out
}

fn parse_env_file_vars(contents: &str) -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = Vec::new();
    for raw_line in contents.lines() {
        let mut line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some(rest) = line.strip_prefix("export ") {
            line = rest.trim();
        }
        let Some(eq) = line.find('=') else {
            continue;
        };
        let key = line[..eq].trim().to_string();
        if key.is_empty() {
            continue;
        }
        let mut val = line[eq + 1..].trim().to_string();
        if val.len() >= 2 {
            let bytes = val.as_bytes();
            let first = bytes[0];
            let last = bytes[bytes.len() - 1];
            if (first == b'"' && last == b'"') || (first == b'\'' && last == b'\'') {
                val = val[1..val.len() - 1].to_string();
            }
        }
        out.push((key, val));
    }
    out
}

fn load_external_credentials(home: &Path) {
    const KEYS: [&str; 5] = [
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "APIFY_TOKEN",
        "OPENROUTER_API_KEY",
        "NVIDIA_API_KEY",
    ];
    let env_path = home.join(".omega_env");
    if let Ok(contents) = std::fs::read_to_string(&env_path) {
        for (key, val) in parse_env_file_vars(&contents) {
            if !KEYS.contains(&key.as_str()) || val.is_empty() {
                continue;
            }
            let already = env::var(&key).map(|v| !v.trim().is_empty()).unwrap_or(false);
            if !already {
                env::set_var(&key, val);
            }
        }
    }
    let db_path = home.join(".local/share/opencode/opencode.db");
    if !db_path.exists() {
        return;
    }
    let conn = match Connection::open_with_flags(
        &db_path,
        rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
    ) {
        Ok(c) => c,
        Err(_) => return,
    };
    let mut stmt = match conn.prepare(
        "SELECT lower(integration_id), value FROM credential WHERE active = 1 AND length(value) > 10",
    ) {
        Ok(s) => s,
        Err(_) => return,
    };
    let rows = stmt.query_map([], |row| {
        Ok((
            row.get::<_, String>(0).unwrap_or_default(),
            row.get::<_, String>(1).unwrap_or_default(),
        ))
    });
    let rows = match rows {
        Ok(r) => r,
        Err(_) => return,
    };
    for row in rows.flatten() {
        let (integration, value) = row;
        let env_key = match integration.trim() {
            "nvidia" => Some("NVIDIA_API_KEY"),
            "openrouter" => Some("OPENROUTER_API_KEY"),
            "gemini" | "google" => Some("GEMINI_API_KEY"),
            _ => None,
        };
        if let Some(k) = env_key {
            let already = env::var(k).map(|v| !v.trim().is_empty()).unwrap_or(false);
            if !already && !value.trim().is_empty() {
                env::set_var(k, value);
            }
        }
    }
}

fn detect_providers(services: &[ServiceStatus]) -> Value {
    load_external_credentials(&home_dir());
    let has_env = |k: &str| env::var(k).map(|v| !v.is_empty()).unwrap_or(false);
    let llm_up = services
        .iter()
        .find(|s| s.port == 8080)
        .map(|s| s.up)
        .unwrap_or(false);
    let agy_exists = home_dir().join(".local/bin/agy").exists()
        || env::var("PATH")
            .unwrap_or_default()
            .split(':')
            .any(|dir| Path::new(dir).join("agy").exists());
    json!({
        "gemini_rest": { "ready": has_env("GEMINI_API_KEY") },
        "openrouter": { "ready": has_env("OPENROUTER_API_KEY") },
        "nvidia": { "ready": has_env("NVIDIA_API_KEY") },
        "local_omega_llm": { "ready": llm_up, "endpoint": "http://127.0.0.1:8080/v1" },
        "agy_native": { "ready": agy_exists },
    })
}

async fn root_html() -> Html<&'static str> {
    Html(FALLBACK_HTML)
}

async fn api_health(State(state): State<Arc<AppState>>) -> Json<Value> {
    let services = state.services.read().await.clone();
    Json(json!({
        "ok": true,
        "engine": "rust",
        "version": env!("CARGO_PKG_VERSION"),
        "uptime_s": state.started_at.elapsed().as_secs(),
        "services": services,
    }))
}

async fn api_status(State(state): State<Arc<AppState>>) -> Json<Value> {
    let services = state.services.read().await.clone();
    let provs = detect_providers(&services);
    let mut ready_names: Vec<String> = Vec::new();
    let mut total = 0usize;
    if let Some(obj) = provs.as_object() {
        total = obj.len();
        for (k, v) in obj {
            if v.get("ready").and_then(|b| b.as_bool()).unwrap_or(false) {
                ready_names.push(k.clone());
            }
        }
    }
    let persistent = get_meta(
        &state,
        "persistent_mode",
        json!({"enabled": false, "goal": "", "thread_id": ""}),
    );
    let git = git_diff_summary(&state).await;
    Json(json!({
        "ok": true,
        "engine": "rust",
        "git": git,
        "providers_ready": ready_names,
        "providers_total": total,
        "persistent": persistent,
        "services": services,
        "db_path": state.db_path.to_string_lossy(),
    }))
}

async fn api_providers(State(state): State<Arc<AppState>>) -> Json<Value> {
    let services = state.services.read().await.clone();
    Json(json!({
        "ok": true,
        "providers": detect_providers(&services),
    }))
}

async fn api_threads(State(state): State<Arc<AppState>>) -> Json<Value> {
    let mut threads: Vec<Value> = Vec::new();
    if let Ok(con) = state.db.lock() {
        if let Ok(mut stmt) = con.prepare(
            "SELECT thread_id, COUNT(*), MAX(ts) FROM events GROUP BY thread_id ORDER BY MAX(ts) DESC LIMIT 30",
        ) {
            if let Ok(rows) = stmt.query_map([], |row| {
                Ok(json!({
                    "thread_id": row.get::<_, String>(0)?,
                    "count": row.get::<_, i64>(1)?,
                    "last_ts": row.get::<_, f64>(2)?,
                }))
            }) {
                for r in rows.flatten() {
                    threads.push(r);
                }
            }
        }
    }
    Json(json!({"ok": true, "threads": threads}))
}

async fn api_thread_events(
    State(state): State<Arc<AppState>>,
    AxumPath(tid): AxumPath<String>,
) -> Json<Value> {
    let mut events: Vec<Value> = Vec::new();
    if let Ok(con) = state.db.lock() {
        if let Ok(mut stmt) = con.prepare(
            "SELECT id, role, payload, ts FROM events WHERE thread_id = ?1 ORDER BY id DESC LIMIT 60",
        ) {
            if let Ok(rows) = stmt.query_map(params![tid], |row| {
                let raw: Option<String> = row.get(2)?;
                let parsed: Value = raw
                    .as_deref()
                    .and_then(|s| serde_json::from_str(s).ok())
                    .unwrap_or(Value::String(raw.unwrap_or_default()));
                Ok(json!({
                    "id": row.get::<_, i64>(0)?,
                    "role": row.get::<_, Option<String>>(1)?,
                    "payload": parsed,
                    "ts": row.get::<_, f64>(3)?,
                }))
            }) {
                for r in rows.flatten() {
                    events.push(r);
                }
            }
        }
    }
    events.reverse();
    Json(json!({"ok": true, "thread_id": tid, "events": events}))
}

async fn api_diff(State(state): State<Arc<AppState>>) -> Json<Value> {
    let mut summary = git_diff_summary(&state).await;
    let (_, diff_txt, _) = run_git(&state.workspace, &["diff", "--no-color", "-U3"]).await;
    let truncated = diff_txt.len() > 32_000;
    let clipped: String = diff_txt.chars().take(32_000).collect();
    if let Some(obj) = summary.as_object_mut() {
        obj.insert("ok".to_string(), Value::Bool(true));
        obj.insert("diff".to_string(), Value::String(clipped));
        obj.insert("truncated".to_string(), Value::Bool(truncated));
    }
    Json(summary)
}

#[derive(Deserialize)]
struct CommitReq {
    message: Option<String>,
    paths: Option<Vec<String>>,
}

async fn api_git_commit(
    State(state): State<Arc<AppState>>,
    Json(body): Json<CommitReq>,
) -> impl IntoResponse {
    let msg = body.message.unwrap_or_default().trim().to_string();
    if msg.is_empty() {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": "commit_message_required"})),
        );
    }
    let paths = body.paths.unwrap_or_default();
    if paths.is_empty() {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": "paths_required"})),
        );
    }
    if paths.iter().any(|path| path.starts_with('/') || path.split('/').any(|part| part == "..")) {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": "invalid_repo_path"})),
        );
    }
    let _guard = state.git_lock.lock().await;
    for path in &paths {
        let (rc, _, err) = run_git(&state.workspace, &["add", "--", path]).await;
        if rc != 0 {
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({"ok": false, "error": err})),
            );
        }
    }
    let (rc2, out2, err2) = run_git(&state.workspace, &["commit", "-m", &msg]).await;
    drop(_guard);
    let git = git_diff_summary(&state).await;
    (
        StatusCode::OK,
        Json(json!({
            "ok": rc2 == 0,
            "stdout": out2,
            "stderr": err2,
            "git": git,
        })),
    )
}

#[derive(Deserialize)]
struct TerminalReq {
    cmd: Option<String>,
}

async fn api_terminal(
    State(state): State<Arc<AppState>>,
    Json(body): Json<TerminalReq>,
) -> impl IntoResponse {
    let cmd = body.cmd.unwrap_or_default().trim().to_string();
    if cmd.is_empty() {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": "empty_cmd"})),
        );
    }
    if is_forbidden_shell(&cmd) || !python_command_allowed(&state, &cmd).await {
        return (
            StatusCode::FORBIDDEN,
            Json(json!({"ok": false, "error": "blocked_by_fail_closed_gate"})),
        );
    }
    let t0 = Instant::now();
    let shell = if Path::new("/system/bin/sh").exists() {
        "/system/bin/sh"
    } else {
        "sh"
    };
    let out = timeout(
        Duration::from_secs(30),
        Command::new(shell)
            .arg("-c")
            .arg(&cmd)
            .current_dir(&state.workspace)
            .stdin(Stdio::null())
            .output(),
    )
    .await;
    let ms = (t0.elapsed().as_secs_f64() * 1000.0 * 10.0).round() / 10.0;
    let payload = match out {
        Ok(Ok(o)) => json!({
            "ok": o.status.success(),
            "rc": o.status.code().unwrap_or(1),
            "stdout": String::from_utf8_lossy(&o.stdout).chars().take(12000).collect::<String>(),
            "stderr": String::from_utf8_lossy(&o.stderr).chars().take(4000).collect::<String>(),
            "ms": ms,
        }),
        Ok(Err(e)) => json!({"ok": false, "rc": 1, "stdout": "", "stderr": e.to_string(), "ms": ms}),
        Err(_) => json!({"ok": false, "rc": 124, "stdout": "", "stderr": "timeout_30s", "ms": ms}),
    };
    (StatusCode::OK, Json(payload))
}

#[derive(Deserialize)]
struct PersistentReq {
    enabled: Option<bool>,
    goal: Option<String>,
    thread_id: Option<String>,
}

async fn api_persistent(
    State(state): State<Arc<AppState>>,
    Json(body): Json<PersistentReq>,
) -> impl IntoResponse {
    let val = json!({
        "enabled": body.enabled.unwrap_or(false),
        "goal": body.goal.unwrap_or_default(),
        "thread_id": body.thread_id.unwrap_or_default(),
    });
    match set_meta(&state, "persistent_mode", &val) {
        Ok(()) => (
            StatusCode::OK,
            Json(json!({"ok": true, "persistent": val})),
        ),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"ok": false, "error": e})),
        ),
    }
}

async fn bridge_python(state: &AppState, code: &str, payload: Value) -> Value {
    let raw_in = serde_json::to_string(&payload).unwrap_or_else(|_| "{}".to_string());
    let out = timeout(
        Duration::from_secs(60),
        Command::new("python3")
            .arg("-c")
            .arg(code)
            .env("OMEGA_DAEMON_PAYLOAD", raw_in)
            .current_dir(&state.workspace)
            .stdin(Stdio::null())
            .output(),
    )
    .await;
    match out {
        Ok(Ok(o)) if o.status.success() => serde_json::from_slice(&o.stdout).unwrap_or_else(|_| {
            json!({
                "ok": true,
                "raw": String::from_utf8_lossy(&o.stdout).trim().to_string()
            })
        }),
        Ok(Ok(o)) => json!({
            "ok": false,
            "rc": o.status.code().unwrap_or(1),
            "stderr": String::from_utf8_lossy(&o.stderr).trim().to_string(),
        }),
        Ok(Err(e)) => json!({"ok": false, "error": e.to_string()}),
        Err(_) => json!({"ok": false, "error": "python_bridge_timeout_60s"}),
    }
}

async fn python_command_allowed(state: &AppState, cmd: &str) -> bool {
    let script = r#"
import json, os
from omega_core.kernel import R2_WORKSPACE, evaluate_tool_call
b = json.loads(os.environ.get("OMEGA_DAEMON_PAYLOAD", "{}"))
d = evaluate_tool_call(
    {"conversationId": "daemon", "toolCall": {"name": "run_command", "args": {"CommandLine": b.get("cmd", "")}}},
    caller_ring=R2_WORKSPACE,
    autonomy_mode=os.environ.get("OMEGA_AUTONOMY_MODE", "PREPARE_ONLY"),
)
print(json.dumps({"allowed": d.decision in ("allow", "auto_approve")}))
"#;
    let result = bridge_python(state, script, json!({"cmd": cmd})).await;
    result.get("allowed").and_then(|value| value.as_bool()).unwrap_or(false)
}

async fn api_run(State(state): State<Arc<AppState>>, Json(body): Json<Value>) -> Json<Value> {
    let script = r#"
import json, os
from omega_core import harness as h
b = json.loads(os.environ.get("OMEGA_DAEMON_PAYLOAD", "{}"))
res = h.run_harness(
    str(b.get("goal") or ""),
    model=str(b.get("model") or "gemini-3.5-flash-lite"),
    thread_id=b.get("thread_id") or None,
    tool_calls=b.get("tool_calls") or None,
    permission_mode=str(b.get("permission_mode") or "read"),
    interaction_mode=str(b.get("interaction_mode") or "normal"),
    forbidden_terms=b.get("forbidden_terms") or None,
    enable_decision2_judge=bool(b.get("enable_decision2_judge", True)),
)
print(json.dumps(res, ensure_ascii=False))
"#;
    let mut res = bridge_python(&state, script, body).await;
    let git = git_diff_summary(&state).await;
    if let Some(obj) = res.as_object_mut() {
        obj.insert("git".to_string(), git);
    }
    Json(res)
}

async fn api_think(State(state): State<Arc<AppState>>, Json(body): Json<Value>) -> Json<Value> {
    let script = r#"
import json, os
from omega_core import enforced_think as et
b = json.loads(os.environ.get("OMEGA_DAEMON_PAYLOAD", "{}"))
goal = str(b.get("goal") or "").strip()
target = str(b.get("target") or goal).strip()
models = b.get("models") or ["gemini-3.5-flash-lite", "gemini-helium", "local_omega_llm"]
res = et.run_enforced_think(
    target, goal,
    models=list(models),
    forbidden_terms=b.get("forbidden_terms") or ["xhigh", "--fast"],
    timeout_s=float(b.get("timeout_s", 22.0)),
)
print(json.dumps(res, ensure_ascii=False))
"#;
    Json(bridge_python(&state, script, body).await)
}


async fn api_metrics(State(state): State<Arc<AppState>>) -> Json<Value> {
    let services = state.services.read().await.clone();
    let rss_kb = read_proc_kv_kb("/proc/self/status", "VmRSS");
    let mem_avail_kb = read_proc_kv_kb("/proc/meminfo", "MemAvailable");
    let mem_total_kb = read_proc_kv_kb("/proc/meminfo", "MemTotal");
    let up_count = services.iter().filter(|s| s.up).count();
    Json(json!({
        "ok": true,
        "engine": "rust",
        "uptime_s": state.started_at.elapsed().as_secs(),
        "rss_kb": rss_kb,
        "mem_available_kb": mem_avail_kb,
        "mem_total_kb": mem_total_kb,
        "services_up": up_count,
        "services_total": services.len(),
        "services": services,
    }))
}

#[derive(Deserialize)]
struct ServiceControlReq {
    service: Option<String>,
    action: Option<String>,
}

async fn api_service_control(
    State(state): State<Arc<AppState>>,
    Json(body): Json<ServiceControlReq>,
) -> impl IntoResponse {
    let target = body.service.unwrap_or_default().trim().to_string();
    let action = body.action.unwrap_or_else(|| "probe".to_string()).trim().to_lowercase();
    let valid_targets = ["omega-llm", "searxng", "1mcp", "mcp-bridge", "scrapling", "all"];
    if !valid_targets.contains(&target.as_str()) {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": "invalid_service", "valid": valid_targets})),
        );
    }
    let names: Vec<&str> = if target == "all" {
        vec!["omega-llm", "searxng", "1mcp", "mcp-bridge", "scrapling"]
    } else {
        vec![target.as_str()]
    };

    match action.as_str() {
        "enable" => {
            for n in &names {
                let _ = set_meta(&state, &format!("service_enabled:{n}"), &Value::Bool(true));
            }
        }
        "disable" => {
            for n in &names {
                let _ = set_meta(&state, &format!("service_enabled:{n}"), &Value::Bool(false));
            }
        }
        "start" | "restart" => {
            for n in &names {
                let _ = set_meta(&state, &format!("service_enabled:{n}"), &Value::Bool(true));
            }
            let mut watched = state.watched.lock().await;
            for svc in watched.iter_mut() {
                if names.contains(&svc.name) {
                    svc.next_try = None;
                    spawn_detached(svc.start_cmd).await;
                    svc.restarts = svc.restarts.saturating_add(1);
                }
            }
            drop(watched);
            tokio::time::sleep(Duration::from_millis(800)).await;
        }
        "probe" => {}
        _ => {
            return (
                StatusCode::BAD_REQUEST,
                Json(json!({"ok": false, "error": "invalid_action", "valid": ["enable", "disable", "start", "restart", "probe"]})),
            );
        }
    }

    let mut watched = state.watched.lock().await;
    let flags: Vec<bool> = watched.iter().map(|w| is_service_enabled(&state, w.name)).collect();
    let services = collect_and_heal(&mut watched, &flags, false, false).await;
    drop(watched);
    *state.services.write().await = services.clone();
    (StatusCode::OK, Json(json!({"ok": true, "service": target, "action": action, "services": services})))
}

async fn api_doctor(State(state): State<Arc<AppState>>) -> Json<Value> {
    let mut watched = state.watched.lock().await;
    let flags: Vec<bool> = watched.iter().map(|w| is_service_enabled(&state, w.name)).collect();
    let services = collect_and_heal(&mut watched, &flags, false, false).await;
    drop(watched);
    *state.services.write().await = services.clone();

    let (sqlite_ok, wal_bytes) = {
        let ok = state
            .db
            .lock()
            .ok()
            .and_then(|con| con.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0)).ok())
            .map(|s| s == "ok")
            .unwrap_or(false);
        let wal_p = PathBuf::from(format!("{}-wal", state.db_path.to_string_lossy()));
        let wal = std::fs::metadata(&wal_p).map(|m| m.len()).unwrap_or(0);
        (ok, wal)
    };
    let omegactld_sock = home_dir().join(".antigem/state/omegactld.sock").exists();
    let rss_kb = read_proc_kv_kb("/proc/self/status", "VmRSS");
    let mem_avail_kb = read_proc_kv_kb("/proc/meminfo", "MemAvailable");
    let git = git_diff_summary(&state).await;

    Json(json!({
        "ok": sqlite_ok,
        "engine": "rust",
        "sqlite_integrity_ok": sqlite_ok,
        "sqlite_wal_bytes": wal_bytes,
        "omegactld_sock_present": omegactld_sock,
        "rss_kb": rss_kb,
        "mem_available_kb": mem_avail_kb,
        "services": services,
        "git": git,
    }))
}

async fn api_heal(State(state): State<Arc<AppState>>) -> Json<Value> {
    let wal_checkpoint = state
        .db
        .lock()
        .ok()
        .map(|con| con.execute_batch("PRAGMA wal_checkpoint(TRUNCATE);").is_ok())
        .unwrap_or(false);

    let mut watched = state.watched.lock().await;
    let flags: Vec<bool> = watched.iter().map(|w| is_service_enabled(&state, w.name)).collect();
    let before = collect_and_heal(&mut watched, &flags, false, false).await;
    let _ = collect_and_heal(&mut watched, &flags, true, true).await;
    drop(watched);

    tokio::time::sleep(Duration::from_millis(1200)).await;

    let mut watched = state.watched.lock().await;
    let after = collect_and_heal(&mut watched, &flags, false, false).await;
    drop(watched);
    *state.services.write().await = after.clone();

    Json(json!({
        "ok": true,
        "wal_checkpoint_ok": wal_checkpoint,
        "before": before,
        "after": after,
    }))
}


async fn api_evolve_signals(State(state): State<Arc<AppState>>) -> Json<Value> {
    let mut incidents: Vec<Value> = Vec::new();
    let mut total_events: i64 = 0;
    if let Ok(con) = state.db.lock() {
        total_events = con
            .query_row("SELECT COUNT(*) FROM events", [], |r| r.get::<_, i64>(0))
            .unwrap_or(0);
        if let Ok(mut stmt) = con.prepare(
            "SELECT sig, detail, count, last_ts, status FROM incidents ORDER BY last_ts DESC LIMIT 20",
        ) {
            if let Ok(rows) = stmt.query_map([], |r| {
                Ok(json!({
                    "sig": r.get::<_, String>(0)?,
                    "detail": r.get::<_, String>(1)?,
                    "count": r.get::<_, i64>(2)?,
                    "last_ts": r.get::<_, f64>(3)?,
                    "status": r.get::<_, String>(4)?,
                }))
            }) {
                for row in rows.flatten() {
                    incidents.push(row);
                }
            }
        }
    }
    Json(json!({
        "ok": true,
        "total_thread_events": total_events,
        "incidents": incidents,
    }))
}

async fn api_evolve_status(State(state): State<Arc<AppState>>) -> Json<Value> {
    let baseline = get_meta(&state, "evolve_baseline", Value::Null);
    let history = get_meta(&state, "evolve_history", json!([]));
    let (_, branches_raw, _) = run_git(&state.workspace, &["branch", "--list", "evolve/*"]).await;
    let branches: Vec<String> = branches_raw
        .lines()
        .map(|l| l.trim().trim_start_matches("* ").to_string())
        .filter(|l| !l.is_empty())
        .collect();
    Json(json!({
        "ok": true,
        "baseline": baseline,
        "history": history,
        "evolve_branches": branches,
    }))
}

async fn api_evolve_baseline(State(state): State<Arc<AppState>>) -> Json<Value> {
    let out = timeout(
        Duration::from_secs(90),
        Command::new("python3")
            .args(["scripts/moss_evolve.py", "baseline"])
            .current_dir(&state.workspace)
            .stdin(Stdio::null())
            .output(),
    )
    .await;
    match out {
        Ok(Ok(o)) => serde_json::from_slice(&o.stdout).unwrap_or_else(|_| {
            json!({"ok": o.status.success(), "stdout": String::from_utf8_lossy(&o.stdout).trim(), "stderr": String::from_utf8_lossy(&o.stderr).trim()})
        }),
        Ok(Err(e)) => json!({"ok": false, "error": e.to_string()}),
        Err(_) => json!({"ok": false, "error": "baseline_timeout_90s"}),
    }
    .into()
}

#[derive(Deserialize)]
struct EvolveStartReq {
    goal: Option<String>,
    model: Option<String>,
    dry_run: Option<bool>,
}

async fn api_evolve_start(
    State(state): State<Arc<AppState>>,
    Json(body): Json<EvolveStartReq>,
) -> impl IntoResponse {
    let goal = body.goal.unwrap_or_default().trim().to_string();
    if goal.is_empty() {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": "goal_required"})),
        );
    }
    let model = body
        .model
        .unwrap_or_else(|| "openrouter/prime-intellect/intellect-4:free".to_string());
    let dry_run = body.dry_run.unwrap_or(false);
    let mut args = vec![
        "scripts/moss_evolve.py".to_string(),
        "run".to_string(),
        "--goal".to_string(),
        goal,
        "--model".to_string(),
        model,
    ];
    if dry_run {
        args.push("--dry-run".to_string());
    }
    let out = timeout(
        Duration::from_secs(150),
        Command::new("python3")
            .args(&args)
            .current_dir(&state.workspace)
            .stdin(Stdio::null())
            .output(),
    )
    .await;
    let payload = match out {
        Ok(Ok(o)) => serde_json::from_slice(&o.stdout).unwrap_or_else(|_| {
            json!({"ok": o.status.success(), "stdout": String::from_utf8_lossy(&o.stdout).trim(), "stderr": String::from_utf8_lossy(&o.stderr).trim()})
        }),
        Ok(Err(e)) => json!({"ok": false, "error": e.to_string()}),
        Err(_) => json!({"ok": false, "error": "evolve_timeout_150s"}),
    };
    let _ = state.sse_tx.send(json!({"type": "evolve_done", "result": payload}).to_string());
    (StatusCode::OK, Json(payload))
}

async fn api_sse(
    State(state): State<Arc<AppState>>,
) -> Sse<impl Stream<Item = Result<Event, Infallible>>> {
    let rx = state.sse_tx.subscribe();
    let stream = BroadcastStream::new(rx).filter_map(|res| match res {
        Ok(msg) => Some(Ok(Event::default().data(msg))),
        Err(_) => None,
    });
    Sse::new(stream).keep_alive(KeepAlive::default())
}

#[tokio::main]
async fn main() {
    load_external_credentials(&home_dir());
    let host = env::var("OMEGA_DAEMON_HOST").unwrap_or_else(|_| DEFAULT_HOST.to_string());
    let port: u16 = env::var("OMEGA_DAEMON_PORT")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(DEFAULT_PORT);
    let workspace = env::var("OMEGA_WORKSPACE")
        .map(PathBuf::from)
        .unwrap_or_else(|_| home_dir().join("projects/Absolute-max"));
    let db_path = env::var("OMEGA_DB_PATH")
        .map(PathBuf::from)
        .unwrap_or_else(|_| home_dir().join(".antigem/state/harness_threads.db"));

    let args: Vec<String> = env::args().collect();
    if args.iter().any(|a| a == "--help" || a == "-h") {
        println!("omega-daemon (rust) — OMEGA OS native supervisor & control plane\nUsage: omega-daemon [--once|--status|--version|--help]");
        return;
    }
    if args.iter().any(|a| a == "--version" || a == "-V") {
        println!("omega-daemon {}", env!("CARGO_PKG_VERSION"));
        return;
    }
    if args.iter().any(|a| a == "--once" || a == "--status") {
        let mut watched = default_watched();
        let flags = vec![true; watched.len()];
        let services = collect_and_heal(&mut watched, &flags, false, false).await;
        if args.iter().any(|a| a == "--status") {
            println!("{}", json!({"ok": true, "engine": "rust", "services": services}));
        } else {
            for svc in &services {
                println!("[{}] {} (:{})", if svc.up { "OK" } else { "DOWN" }, svc.name, svc.port);
            }
        }
        return;
    }

    let auto_restart = env::var("OMEGA_AUTO_RESTART")
        .map(|v| v != "0" && v.to_lowercase() != "false")
        .unwrap_or(true);

    let auth_token = load_or_create_token();
    let con = open_db(&db_path).expect("failed to open SQLite WAL database");
    let mut watched = default_watched();
    let init_flags = vec![true; watched.len()];
    let initial_services = collect_and_heal(&mut watched, &init_flags, false, false).await;
    let (sse_tx, _) = broadcast::channel::<String>(32);

    let state = Arc::new(AppState {
        workspace,
        db_path,
        auth_token,
        db: Mutex::new(con),
        git_lock: tokio::sync::Mutex::new(()),
        services: RwLock::new(initial_services),
        watched: tokio::sync::Mutex::new(watched),
        started_at: Instant::now(),
        sse_tx,
    });

    // Background self-healing watchdog task (15s cadence, exponential backoff, respects enable/disable toggles)
    let wd_state = state.clone();
    tokio::spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(15));
        loop {
            tick.tick().await;
            let services = {
                let mut w = wd_state.watched.lock().await;
                let flags: Vec<bool> = w.iter().map(|s| is_service_enabled(&wd_state, s.name)).collect();
                collect_and_heal(&mut w, &flags, auto_restart, false).await
            };
            {
                let mut rw = wd_state.services.write().await;
                *rw = services.clone();
            }
            for svc in &services {
                let sig = format!("service_down:{}", svc.name);
                if svc.circuit_open {
                    record_incident(&wd_state, &sig, &format!("{}:{} circuit opened after {} failures", svc.name, svc.port, svc.fail_count));
                } else if svc.up {
                    resolve_incident(&wd_state, &sig);
                }
            }
            let evt = json!({
                "type": "heartbeat",
                "ts": now_epoch_f64(),
                "auto_restart": auto_restart,
                "services": services,
            });
            let _ = wd_state.sse_tx.send(evt.to_string());
        }
    });

    let app = Router::new()
        .route("/", get(root_html))
        .route("/index.html", get(root_html))
        .route("/api/health", get(api_health))
        .route("/api/metrics", get(api_metrics))
        .route("/api/doctor", post(api_doctor))
        .route("/api/heal", post(api_heal))
        .route("/api/services/control", post(api_service_control))
        .route("/api/evolve/signals", get(api_evolve_signals))
        .route("/api/evolve/status", get(api_evolve_status))
        .route("/api/evolve/baseline", post(api_evolve_baseline))
        .route("/api/evolve/start", post(api_evolve_start))
        .route("/api/organism/state", get(api_organism_state))
        .route("/api/organism/outcome", post(api_organism_outcome))
        .route("/api/status", get(api_status))
        .route("/api/providers", get(api_providers))
        .route("/api/threads", get(api_threads))
        .route("/api/threads/:id", get(api_thread_events))
        .route("/api/diff", get(api_diff))
        .route("/api/git/commit", post(api_git_commit))
        .route("/api/terminal", post(api_terminal))
        .route("/api/persistent", post(api_persistent))
        .route("/api/run", post(api_run))
        .route("/api/think", post(api_think))
        .route("/api/sse", get(api_sse))
        .layer(middleware::from_fn_with_state(state.clone(), auth_middleware))
        .with_state(state);

    let addr: SocketAddr = format!("{host}:{port}")
        .parse()
        .expect("invalid listen address");
    println!("omega-daemon (rust) listening on http://{addr}");
    let listener = tokio::net::TcpListener::bind(addr)
        .await
        .expect("failed to bind TCP listener");
    axum::serve(listener, app).await.expect("server error");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_omega_env_exports_and_quotes() {
        let vars = parse_env_file_vars(
            "# comment\nexport GEMINI_API_KEY=\"abc123\"\nGOOGLE_API_KEY='xyz789'\nAPIFY_TOKEN=plain-token\n\n# another\nOPENROUTER_API_KEY=\" spaced \"\n",
        );
        assert_eq!(
            vars,
            vec![
                ("GEMINI_API_KEY".to_string(), "abc123".to_string()),
                ("GOOGLE_API_KEY".to_string(), "xyz789".to_string()),
                ("APIFY_TOKEN".to_string(), "plain-token".to_string()),
                ("OPENROUTER_API_KEY".to_string(), " spaced ".to_string()),
            ]
        );
    }

    #[test]
    fn shell_guard_blocks_forbidden_commands() {
        assert!(is_forbidden_shell("su -c id"));
        assert!(is_forbidden_shell("ls && pkg install rust"));
        assert!(is_forbidden_shell("cat /tmp/foo"));
        assert!(!is_forbidden_shell("git status --short"));
        assert!(!is_forbidden_shell("echo hello world"));
    }
}
