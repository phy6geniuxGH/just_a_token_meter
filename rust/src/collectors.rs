use chrono::{DateTime, Local, TimeZone, Utc};
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};
use std::any::Any;
use std::sync::{Arc, Mutex};
use walkdir::WalkDir;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Timeframe {
    FiveH,
    Today,
    SevenD,
    ThirtyD,
    All,
}

impl Timeframe {
    pub const ALL: [Timeframe; 5] = [
        Timeframe::FiveH,
        Timeframe::Today,
        Timeframe::SevenD,
        Timeframe::ThirtyD,
        Timeframe::All,
    ];

    pub fn label(self) -> &'static str {
        match self {
            Timeframe::FiveH => "5h",
            Timeframe::Today => "Today",
            Timeframe::SevenD => "7d",
            Timeframe::ThirtyD => "30d",
            Timeframe::All => "All",
        }
    }

    pub fn cutoff_secs(self, now_secs: i64) -> Option<i64> {
        match self {
            Timeframe::FiveH => Some(now_secs - 5 * 3600),
            Timeframe::Today => {
                let local_now = Local
                    .timestamp_opt(now_secs, 0)
                    .single()
                    .unwrap_or_else(Local::now);
                let start = local_now
                    .date_naive()
                    .and_hms_opt(0, 0, 0)
                    .and_then(|dt| Local.from_local_datetime(&dt).single())
                    .map(|dt| dt.timestamp())
                    .unwrap_or(now_secs - 86400);
                Some(start)
            }
            Timeframe::SevenD => Some(now_secs - 7 * 86400),
            Timeframe::ThirtyD => Some(now_secs - 30 * 86400),
            Timeframe::All => None,
        }
    }
}

#[derive(Clone, Debug)]
pub struct CustomCaps {
    pub claude_5h_m: f64,
    pub claude_7d_m: f64,
    pub google_5h_m: f64,
    pub google_7d_m: f64,
}

impl Default for CustomCaps {
    fn default() -> Self {
        Self {
            claude_5h_m: 110.0,
            claude_7d_m: 700.0,
            google_5h_m: 75.0,
            google_7d_m: 350.0,
        }
    }
}

#[derive(Clone, Debug)]
pub struct AgentSummary {
    pub agent: String,
    pub display_name: String,
    pub tier: String,
    pub logo_kind: String,
    pub accent_rgb: [u8; 3],
    pub total_tokens: u64,
    pub window_5h_tokens: u64,
    pub window_7d_tokens: u64,
    pub avail_5h_pct: Option<f32>,
    pub avail_7d_pct: Option<f32>,
    pub limit_5h_is_live: bool,
    pub limit_7d_is_live: bool,
    pub resets_5h_at: Option<i64>,
    pub resets_7d_at: Option<i64>,
    /// When the server reading behind each bar was taken (0 = unknown); shown when not live.
    pub as_of_5h: i64,
    pub as_of_7d: i64,
    pub last_activity: Option<i64>,
    pub model_usage: Vec<(String, u64)>,
    pub daily_tokens: HashMap<String, u64>,
}

pub fn format_tokens(n: u64) -> String {
    if n >= 1_000_000_000 {
        format!("{:.2}B", n as f64 / 1e9)
    } else if n >= 1_000_000 {
        format!("{:.2}M", n as f64 / 1e6)
    } else if n >= 1_000 {
        format!("{:.1}K", n as f64 / 1e3)
    } else {
        n.to_string()
    }
}

pub fn format_relative_time(ts: Option<i64>) -> String {
    let Some(t) = ts else {
        return "No activity".into();
    };
    let diff = (Utc::now().timestamp() - t).max(0);
    if diff < 60 {
        "just now".into()
    } else if diff < 3600 {
        format!("{}m ago", diff / 60)
    } else if diff < 86400 {
        format!("{}h ago", diff / 3600)
    } else {
        format!("{}d ago", diff / 86400)
    }
}

/// Shown instead of a countdown while no 5h window is running (Python & Rust `RESET_IDLE_TEXT`).
pub const RESET_IDLE_TEXT: &str = "on next use";

/// True when Claude has no 5h window running, so there is no reset time to count down to.
/// Claude's 5h window starts with the first message after the previous window ends. Mirrors Python.
pub fn is_5h_idle(s: &AgentSummary) -> bool {
    s.agent == "claude"
        && s.resets_5h_at.is_none()
        && s.window_5h_tokens == 0
        && s.avail_5h_pct.map_or(false, |p| p >= 99.5)
}

pub fn format_reset_time_and_eta(ts: Option<i64>, include_date: bool) -> String {
    let Some(t) = ts else {
        return "—".into();
    };
    let Some(dt_utc) = DateTime::from_timestamp(t, 0) else {
        return "—".into();
    };
    let dt_local = dt_utc.with_timezone(&Local);
    let clock = if include_date {
        dt_local.format("%b %d %H:%M").to_string()
    } else {
        dt_local.format("%H:%M").to_string()
    };
    let diff = t - Utc::now().timestamp();
    let eta = if diff <= 0 {
        "now".into()
    } else {
        let days = diff / 86400;
        let hours = (diff % 86400) / 3600;
        let mins = (diff % 3600) / 60;
        if days > 0 {
            format!("{}d {}h", days, hours)
        } else if hours > 0 {
            format!("{}h {}m", hours, mins)
        } else {
            format!("{}m", mins.max(1))
        }
    };
    format!("{} ({})", clock, eta)
}

fn day_key(ts: i64) -> String {
    DateTime::from_timestamp(ts, 0)
        .map(|dt| dt.with_timezone(&Local).format("%Y-%m-%d").to_string())
        .unwrap_or_default()
}

fn parse_ts(v: Option<&Value>) -> Option<i64> {
    let val = v?;
    if let Some(n) = val.as_i64() {
        return Some(if n > 1_000_000_000_000 { n / 1000 } else { n });
    }
    if let Some(f) = val.as_f64() {
        let n = f as i64;
        return Some(if n > 1_000_000_000_000 { n / 1000 } else { n });
    }
    let s = val.as_str()?.trim();
    if let Ok(dt) = DateTime::parse_from_rfc3339(s) {
        return Some(dt.timestamp());
    }
    // Like Python `datetime.fromisoformat`: a timestamp without an offset is taken as UTC.
    for fmt in ["%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%d %H:%M:%S%.f", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"] {
        if let Ok(dt) = chrono::NaiveDateTime::parse_from_str(s, fmt) {
            return Some(dt.and_utc().timestamp());
        }
    }
    if let Ok(dt) = DateTime::parse_from_str(s, "%Y-%m-%d %H:%M:%S%.f%:z") {
        return Some(dt.timestamp());
    }
    None
}

fn file_mtime(path: &Path) -> i64 {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_secs() as i64)
        .unwrap_or_else(|| Utc::now().timestamp())
}

fn normalize_model(agent: &str, raw: &str) -> &'static str {
    let m = raw.to_lowercase();
    match agent {
        "claude" => {
            if m.contains("opus") {
                "Opus"
            } else if m.contains("sonnet") {
                "Sonnet"
            } else if m.contains("haiku") {
                "Haiku"
            } else {
                "Other"
            }
        }
        "codex" => {
            if m.contains("astra") {
                "Astra"
            } else if m.contains("sol") {
                "Sol"
            } else if m.contains("terra") {
                "Terra"
            } else if m.contains("luna") {
                "Luna"
            } else {
                "Other"
            }
        }
        "gemini" => {
            if m.contains("opus") {
                "Opus"
            } else if m.contains("sonnet") {
                "Sonnet"
            } else if m.contains("neon") {
                "Neon"
            } else if m.contains("carbon") {
                "Carbon"
            } else if m.contains("hydrogen") {
                "Hydrogen"
            } else if m.contains("flash") {
                "Flash"
            } else if m.contains("pro") {
                "Pro"
            } else {
                "Other"
            }
        }
        _ => "Other",
    }
}

fn canonical_order(agent: &str) -> &'static [&'static str] {
    match agent {
        "claude" => &["Opus", "Sonnet", "Haiku"],
        "codex" => &["Astra", "Sol", "Terra", "Luna"],
        "gemini" => &["Neon", "Carbon", "Hydrogen", "Pro", "Flash", "Opus", "Sonnet"],
        _ => &[],
    }
}

fn finalize_models(agent: &str, map: &HashMap<String, u64>) -> Vec<(String, u64)> {
    let mut out = Vec::new();
    for &k in canonical_order(agent) {
        out.push((k.to_string(), *map.get(k).unwrap_or(&0)));
    }
    if let Some(&other) = map.get("Other") {
        if other > 0 {
            out.push(("Other".to_string(), other));
        }
    }
    out
}

fn detect_claude_tier(home: &Path) -> String {
    let p = home.join(".claude").join(".credentials.json");
    if let Ok(text) = fs::read_to_string(p) {
        if let Ok(v) = serde_json::from_str::<Value>(&text) {
            if let Some(sub) = v
                .get("claudeAiOauth")
                .and_then(|o| o.get("subscriptionType"))
                .and_then(|s| s.as_str())
            {
                let mut chars = sub.chars();
                if let Some(first) = chars.next() {
                    return first.to_uppercase().collect::<String>() + chars.as_str();
                }
            }
        }
    }
    "Pro".into()
}

fn detect_openai_tier(home: &Path) -> String {
    let p = home.join(".codex").join("auth.json");
    if let Ok(text) = fs::read_to_string(p) {
        if let Ok(v) = serde_json::from_str::<Value>(&text) {
            if let Some(mode) = v.get("auth_mode").and_then(|s| s.as_str()) {
                if mode.eq_ignore_ascii_case("chatgpt") {
                    return "Plus".into();
                }
                if mode.eq_ignore_ascii_case("api_key") {
                    return "API".into();
                }
            }
        }
    }
    "Plus".into()
}

fn detect_google_tier(home: &Path) -> String {
    let g = home.join(".gemini");
    let acct = g.join("google_accounts.json");
    if let Ok(text) = fs::read_to_string(acct) {
        if let Ok(v) = serde_json::from_str::<Value>(&text) {
            if let Some(active) = v.get("active").and_then(Value::as_str) {
                let lower = active.trim().to_lowercase();
                if lower.contains('@') && !lower.ends_with("@gmail.com") {
                    return "Workspace".into();
                }
                if !lower.is_empty() {
                    return "Pro".into();
                }
            }
        }
    }
    if g.join("oauth_creds.json").exists() {
        return "Pro".into();
    }
    "API".into()
}

fn pct_from_cap(used: u64, cap_millions: f64) -> Option<f32> {
    if cap_millions <= 0.0 {
        return None;
    }
    let cap = cap_millions * 1_000_000.0;
    Some(((1.0 - (used as f64 / cap)).clamp(0.0, 1.0) * 100.0) as f32)
}

fn compute_fixed_window(
    events: &[(i64, u64)],
    window_secs: i64,
    now_ts: i64,
    snap_hour: bool,
) -> (u64, Option<i64>) {
    if events.is_empty() {
        return (0, None);
    }
    let min_ts = now_ts - (30 * 86400).max(window_secs * 3);
    let mut recent: Vec<(i64, u64)> = events
        .iter()
        .copied()
        .filter(|(ts, _)| *ts >= min_ts)
        .collect();
    if recent.is_empty() {
        return (0, None);
    }
    recent.sort_by_key(|(ts, _)| *ts);

    let mut block_end: Option<i64> = None;
    let mut block_tokens = 0u64;
    for (ts, tot) in recent {
        if block_end.map_or(true, |be| ts >= be) {
            let bs = if snap_hour { (ts / 3600) * 3600 } else { ts };
            block_end = Some(bs + window_secs);
            block_tokens = tot;
        } else {
            block_tokens += tot;
        }
    }
    match block_end {
        Some(be) if now_ts < be => (block_tokens, Some(be)),
        _ => (0, None),
    }
}

// Calibration guards for server quota readings (mirror of collectors.py).
/// Below this, integer-rounded server percentages are too coarse to calibrate.
pub const CALIB_MIN_USED_PCT: f64 = 5.0;
/// Minimum local tokens inside the window at the reading.
pub const CALIB_MIN_TOKENS: u64 = 1_000_000;
/// The calibrated capacity never drops below 25% of the default cap.
pub const CAP_FLOOR_FRACTION: f64 = 0.25;
/// A stored calibration is reused for at most one week.
pub const CALIB_MAX_AGE_SECS: i64 = 7 * 86400;
/// Without a fresh reading, estimates rise at most 25 points.
pub const MAX_PROJECTED_RISE_PCT: f64 = 25.0;
/// A server reading counts as live only while it is this fresh. Quotas are shared with surfaces that
/// leave no local logs (claude.ai, desktop and cloud sessions), so "no local tokens since" does not
/// mean "nothing changed". Mirrors Python `LIVE_MAX_AGE_SECS`.
pub const LIVE_MAX_AGE_SECS: i64 = 600;

/// Estimates the token capacity of a quota window. Returns (cap, reliable_measurement).
/// Local logs only see this machine while the server percentage also counts the web, the desktop
/// app, other PCs and cloud tasks, so `tokens_at_reading / used_fraction` is a LOWER bound of the
/// true capacity and the largest recent reliable measurement is the best estimate:
/// - reliable measurement (used >= 5% and >= 1M local tokens): cap = max(measured, prev_cap)
/// - otherwise: prev_cap if known, else a rough measurement (used >= 1%), else default_cap
/// - never below CAP_FLOOR_FRACTION * default_cap
/// `reliable_measurement` is the raw measured cap when reliable (to be stored), else 0.0.
pub fn calibrate_cap(
    events: &[(i64, u64)],
    window_secs: i64,
    rec_ts: i64,
    used_pct: Option<f64>,
    resets_at: Option<i64>,
    default_cap: f64,
    prev_cap: f64,
) -> (f64, f64) {
    let mut measured = 0.0;
    let mut reliable = 0.0;
    if let Some(pct) = used_pct {
        if rec_ts > 0 && pct >= 1.0 {
            let start = resets_at.map(|r| r - window_secs).unwrap_or(rec_ts - window_secs);
            let tok: u64 = events
                .iter()
                .filter(|(ts, _)| *ts >= start && *ts <= rec_ts)
                .map(|(_, t)| *t)
                .sum();
            if tok > 0 {
                measured = tok as f64 / (pct / 100.0);
                if pct >= CALIB_MIN_USED_PCT && tok >= CALIB_MIN_TOKENS {
                    reliable = measured;
                }
            }
        }
    }
    let cap = if reliable > 0.0 {
        reliable.max(prev_cap)
    } else if prev_cap > 0.0 {
        prev_cap
    } else if measured > 0.0 {
        measured
    } else {
        default_cap
    };
    (cap.max(CAP_FLOOR_FRACTION * default_cap), reliable)
}

/// Caps an estimate at 100% and at MAX_PROJECTED_RISE_PCT above the last server value.
fn bounded_estimate(value: f64, base_pct: f64) -> f64 {
    value.min(100.0).min(base_pct + MAX_PROJECTED_RISE_PCT)
}

/// Projects a server quota reading (taken at `rec_ts`) onto `now_ts`.
/// Returns (used_pct, resets_at, is_live, window_tokens). Mirrors Python `_project_quota_reading`.
/// `cap` is the window's token capacity from `calibrate_cap` (0 = unknown).
/// - current window, no tokens since the reading -> exact server value (live)
/// - current window, tokens since -> server value + delta / cap (estimate)
/// - window already reset but not re-polled -> roll forward, estimate from tokens since reset
///   (0 tokens -> 0% used, still an estimate)
/// - a reading with an unknown time (`rec_ts <= 0`) is never shown as live
/// - a reading older than LIVE_MAX_AGE_SECS is never shown as live (value kept, marked estimate)
/// - estimates rise at most MAX_PROJECTED_RISE_PCT above the server value (0 after a reset)
#[allow(clippy::too_many_arguments)]
pub fn project_quota_reading(
    events: &[(i64, u64)],
    window_secs: i64,
    now_ts: i64,
    rec_ts: i64,
    used_pct: Option<f64>,
    resets_at: Option<i64>,
    cap: f64,
    recurring: bool,
    snap_hour: bool,
) -> Option<(f64, Option<i64>, bool, u64)> {
    let used_pct = used_pct?.clamp(0.0, 100.0);
    let exact_time = rec_ts > 0;
    let fresh = exact_time && now_ts - rec_ts < LIVE_MAX_AGE_SECS;
    let sum_where = |f: &dyn Fn(i64) -> bool| -> u64 {
        events.iter().filter(|(ts, _)| f(*ts)).map(|(_, t)| *t).sum()
    };

    let Some(resets_at) = resets_at else {
        if !exact_time || now_ts - rec_ts >= window_secs {
            return None;
        }
        let delta = sum_where(&|ts| ts > rec_ts);
        let win_tok = sum_where(&|ts| ts >= rec_ts - window_secs);
        if delta == 0 || now_ts - rec_ts < 120 {
            return Some((used_pct, None, fresh, win_tok));
        }
        if cap > 0.0 {
            let used = bounded_estimate(used_pct + delta as f64 / cap * 100.0, used_pct);
            return Some((used, None, false, win_tok));
        }
        return Some((used_pct, None, false, win_tok));
    };

    let old_start = resets_at - window_secs;
    if resets_at > now_ts {
        let win_tok = sum_where(&|ts| ts >= old_start);
        let delta = sum_where(&|ts| ts >= old_start && exact_time && ts > rec_ts);
        if delta == 0 || (exact_time && now_ts - rec_ts < 120) {
            return Some((used_pct, Some(resets_at), fresh, win_tok));
        }
        if cap <= 0.0 {
            return Some((used_pct, Some(resets_at), false, win_tok));
        }
        let used = bounded_estimate(used_pct + delta as f64 / cap * 100.0, used_pct);
        return Some((used, Some(resets_at), false, win_tok));
    }

    // Window already reset but the provider has not been re-polled yet (an inference, not live).
    let (new_start, new_reset) = if recurring {
        let k = (now_ts - resets_at) / window_secs + 1;
        let nr = resets_at + k * window_secs;
        (nr - window_secs, nr)
    } else {
        let mut after: Vec<i64> = events
            .iter()
            .filter(|(ts, t)| *ts >= resets_at && *t > 0)
            .map(|(ts, _)| *ts)
            .collect();
        after.sort_unstable();
        let mut start: Option<i64> = None;
        for ts in after {
            if start.map_or(true, |st| ts >= st + window_secs) {
                start = Some(if snap_hour { (ts / 3600) * 3600 } else { ts });
            }
        }
        match start {
            Some(st) if st + window_secs > now_ts => (st, st + window_secs),
            _ => return Some((0.0, None, false, 0)),
        }
    };
    let count_from = new_start.max(resets_at);
    let win_tok = sum_where(&|ts| ts >= count_from);
    if win_tok == 0 {
        return Some((0.0, Some(new_reset), false, 0));
    }
    if cap <= 0.0 {
        return None;
    }
    Some((bounded_estimate(win_tok as f64 / cap * 100.0, 0.0), Some(new_reset), false, win_tok))
}

/// Last good capacity calibration per "agent:window" -> (cap tokens, reading time).
/// Persisted to `<config dir>/token_meter/quota_state.json` (memory-only in tests).
#[cfg(not(test))]
static CAP_STORE: Mutex<Option<HashMap<String, (f64, i64)>>> = Mutex::new(None);

#[cfg(test)]
thread_local! {
    // Tests run on parallel threads; each test gets its own memory-only store.
    static TEST_CAP_STORE: std::cell::RefCell<HashMap<String, (f64, i64)>> = std::cell::RefCell::new(HashMap::new());
}

fn with_cap_store<R>(f: impl FnOnce(&mut HashMap<String, (f64, i64)>) -> R) -> R {
    #[cfg(test)]
    {
        TEST_CAP_STORE.with(|cell| f(&mut cell.borrow_mut()))
    }
    #[cfg(not(test))]
    {
        let mut guard = CAP_STORE.lock().unwrap_or_else(|e| e.into_inner());
        f(guard.get_or_insert_with(load_cap_store))
    }
}

fn cap_store_path() -> Option<PathBuf> {
    if cfg!(test) {
        return None;
    }
    dirs::config_dir().map(|d| d.join("token_meter").join("quota_state.json"))
}

#[cfg(not(test))]
fn load_cap_store() -> HashMap<String, (f64, i64)> {
    let mut out = HashMap::new();
    let Some(path) = cap_store_path() else {
        return out;
    };
    let Ok(text) = fs::read_to_string(path) else {
        return out;
    };
    let Ok(v) = serde_json::from_str::<Value>(&text) else {
        return out;
    };
    if let Some(caps) = v.get("calibrated_caps").and_then(Value::as_object) {
        for (k, e) in caps {
            let cap = e.get("cap").and_then(Value::as_f64).unwrap_or(0.0);
            let ts = e.get("ts").and_then(Value::as_f64).unwrap_or(0.0) as i64;
            if cap > 0.0 && ts > 0 {
                out.insert(k.clone(), (cap, ts));
            }
        }
    }
    out
}

fn save_cap_store(store: &HashMap<String, (f64, i64)>) {
    let Some(path) = cap_store_path() else {
        return;
    };
    if let Some(dir) = path.parent() {
        let _ = fs::create_dir_all(dir);
    }
    let caps: serde_json::Map<String, Value> = store
        .iter()
        .map(|(k, (cap, ts))| (k.clone(), serde_json::json!({ "cap": cap, "ts": ts })))
        .collect();
    let body = serde_json::json!({ "calibrated_caps": caps });
    let tmp = path.with_extension("json.tmp");
    if fs::write(&tmp, serde_json::to_string_pretty(&body).unwrap_or_default()).is_ok() {
        let _ = fs::rename(&tmp, &path);
    }
}

/// Capacity for one window, reusing and updating the stored last good calibration.
/// A reliable measurement is stored only when it is the new best (largest) lower bound, so an
/// older larger value keeps winning until it ages out after CALIB_MAX_AGE_SECS.
#[allow(clippy::too_many_arguments)]
fn calibrated_cap(
    agent: &str,
    win: &str,
    events: &[(i64, u64)],
    window_secs: i64,
    now_ts: i64,
    rec_ts: i64,
    used_pct: Option<f64>,
    resets_at: Option<i64>,
    default_cap: f64,
) -> f64 {
    let key = format!("{}:{}", agent, win);
    with_cap_store(|store| calibrated_cap_in(store, key, events, window_secs, now_ts, rec_ts, used_pct, resets_at, default_cap))
}

#[allow(clippy::too_many_arguments)]
fn calibrated_cap_in(
    store: &mut HashMap<String, (f64, i64)>,
    key: String,
    events: &[(i64, u64)],
    window_secs: i64,
    now_ts: i64,
    rec_ts: i64,
    used_pct: Option<f64>,
    resets_at: Option<i64>,
    default_cap: f64,
) -> f64 {
    let prev_cap = store
        .get(&key)
        .filter(|(_, ts)| now_ts - *ts < CALIB_MAX_AGE_SECS)
        .map(|(c, _)| *c)
        .unwrap_or(0.0);
    let (cap, measured) = calibrate_cap(events, window_secs, rec_ts, used_pct, resets_at, default_cap, prev_cap);
    if measured > 0.0 && measured >= prev_cap {
        let new_entry = (measured, rec_ts);
        if store.get(&key) != Some(&new_entry) {
            store.insert(key, new_entry);
            save_cap_store(store);
        }
    }
    cap
}

struct CachedWindow {
    pct: Option<f64>,
    resets_at: Option<i64>,
}

struct ClaudeCachedUtil {
    fetched_ts: i64,
    /// False when `fetchedAtMs` was missing and the file's modified time stands in for it.
    fetched_exact: bool,
    five_hour: Option<CachedWindow>,
    seven_day: Option<CachedWindow>,
}

fn read_claude_cached_utilization(home: &Path) -> Option<ClaudeCachedUtil> {
    let p = home.join(".claude.json");
    let text = fs::read_to_string(&p).ok()?;
    let v: Value = serde_json::from_str(&text).ok()?;
    let cuu = v.get("cachedUsageUtilization")?;
    let util = cuu.get("utilization")?;
    // No fetch time: use the file's modified time, an upper bound of the fetch time. The reading
    // is then never shown as live (see collect_claude).
    let exact_ts = parse_ts(cuu.get("fetchedAtMs")).filter(|t| *t > 0);
    let fetched_exact = exact_ts.is_some();
    let fetched_ts = exact_ts.unwrap_or_else(|| file_mtime(&p));
    let parse_win = |k: &str| -> Option<CachedWindow> {
        let w = util.get(k)?;
        if !w.is_object() {
            return None;
        }
        let pct = w
            .get("utilization_precise")
            .and_then(Value::as_f64)
            .or_else(|| w.get("utilization").and_then(Value::as_f64));
        let resets_at = parse_ts(w.get("resets_at"));
        Some(CachedWindow { pct, resets_at })
    };
    Some(ClaudeCachedUtil {
        fetched_ts,
        fetched_exact,
        five_hour: parse_win("five_hour"),
        seven_day: parse_win("seven_day"),
    })
}

// ---------------------------------------------------------------------------------------------
// Parsed-file cache (mirror of Python `_FileCache`): results are reused while a file's modified
// time and size are unchanged, so each refresh only re-parses files that grew.
// ---------------------------------------------------------------------------------------------
type CacheEntry = (u128, u64, Arc<dyn Any + Send + Sync>);
static PARSE_CACHE: Mutex<Option<HashMap<(&'static str, PathBuf), CacheEntry>>> = Mutex::new(None);

fn file_stamp(path: &Path) -> Option<(u128, u64)> {
    let md = fs::metadata(path).ok()?;
    let mt = md
        .modified()
        .ok()?
        .duration_since(std::time::UNIX_EPOCH)
        .ok()?
        .as_nanos();
    Some((mt, md.len()))
}

fn cached_parse<T, F>(kind: &'static str, path: &Path, parse: F) -> T
where
    T: Clone + Send + Sync + 'static,
    F: FnOnce() -> T,
{
    let stamp = file_stamp(path);
    let key = (kind, path.to_path_buf());
    if let Some((mt, len)) = stamp {
        let guard = PARSE_CACHE.lock().unwrap_or_else(|e| e.into_inner());
        if let Some((cmt, clen, val)) = guard.as_ref().and_then(|m| m.get(&key)) {
            if *cmt == mt && *clen == len {
                if let Some(v) = val.downcast_ref::<T>() {
                    return v.clone();
                }
            }
        }
    }
    let value = parse();
    if let Some((mt, len)) = stamp {
        let mut guard = PARSE_CACHE.lock().unwrap_or_else(|e| e.into_inner());
        guard
            .get_or_insert_with(HashMap::new)
            .insert(key, (mt, len, Arc::new(value.clone())));
    }
    value
}

/// Lenient integer read (mirror of Python `_to_int`): numbers and numeric strings, else 0.
fn val_u64(v: Option<&Value>) -> u64 {
    match v {
        Some(Value::Number(n)) => n
            .as_u64()
            .or_else(|| n.as_f64().filter(|f| f.is_finite() && *f >= 0.0).map(|f| f as u64))
            .unwrap_or(0),
        Some(Value::String(s)) => s.trim().parse::<f64>().ok().filter(|f| f.is_finite() && *f >= 0.0).map(|f| f as u64).unwrap_or(0),
        _ => 0,
    }
}

/// One usage event: (timestamp, total tokens, model).
type Ev = (i64, u64, String);

/// Claude session log -> {dedup key: event}. The key is the message id + request id, which is
/// global: resumed / forked sessions copy earlier messages into new files.
fn parse_claude_file(path: &Path) -> HashMap<String, Ev> {
    cached_parse("claude", path, || {
        let mut by_msg: HashMap<String, Ev> = HashMap::new();
        let Ok(file) = fs::File::open(path) else {
            return by_msg;
        };
        let mtime = file_mtime(path);
        for (idx, line) in BufReader::new(file).lines().flatten().enumerate() {
            if !line.contains("\"usage\"") {
                continue;
            }
            let Ok(v) = serde_json::from_str::<Value>(&line) else {
                continue;
            };
            let Some(msg) = v.get("message") else {
                continue;
            };
            let Some(usage) = msg.get("usage").filter(|u| u.is_object()) else {
                continue;
            };
            let tot = val_u64(usage.get("input_tokens"))
                + val_u64(usage.get("cache_creation_input_tokens"))
                + val_u64(usage.get("cache_read_input_tokens"))
                + val_u64(usage.get("output_tokens"));
            if tot == 0 {
                continue;
            }
            let ts = parse_ts(v.get("timestamp")).unwrap_or(mtime);
            let model = msg.get("model").and_then(Value::as_str).unwrap_or("").to_string();
            let msg_id = msg.get("id").and_then(Value::as_str).unwrap_or("");
            let req_id = v.get("requestId").and_then(Value::as_str).unwrap_or("");
            let key = if !msg_id.is_empty() || !req_id.is_empty() {
                format!("{}:{}", msg_id, req_id)
            } else {
                format!("{}:{}", path.display(), idx)
            };
            if by_msg.get(&key).map_or(true, |e| tot >= e.1) {
                by_msg.insert(key, (ts, tot, model));
            }
        }
        by_msg
    })
}

#[allow(clippy::too_many_arguments)]
fn collect_claude(
    home: &Path,
    now_ts: i64,
    cutoff: Option<i64>,
    _cutoff_5h: i64,
    _cutoff_7d: i64,
    cutoff_hist: i64,
    caps: &CustomCaps,
    orca: &LiveQuotaMap,
    live_cli: &LiveQuotaMap,
) -> AgentSummary {
    let mut total_tokens = 0u64;
    let mut last_act: Option<i64> = None;
    let mut models: HashMap<String, u64> = HashMap::new();
    let mut daily: HashMap<String, u64> = HashMap::new();

    let cached_util = read_claude_cached_utilization(home);
    let fetched_ts = cached_util.as_ref().map(|c| c.fetched_ts).unwrap_or(0);
    let fetched_exact = cached_util.as_ref().map(|c| c.fetched_exact).unwrap_or(false);

    // Dedup across files: keep the largest usage per message key.
    let mut merged: HashMap<String, Ev> = HashMap::new();
    let root = home.join(".claude").join("projects");
    if root.exists() {
        for entry in WalkDir::new(&root).into_iter().flatten() {
            let path = entry.path();
            if path.extension().and_then(|e| e.to_str()) != Some("jsonl") {
                continue;
            }
            for (key, ev) in parse_claude_file(path) {
                if merged.get(&key).map_or(true, |e| ev.1 > e.1) {
                    merged.insert(key, ev);
                }
            }
        }
    }
    let mut all_events: Vec<(i64, u64)> = Vec::with_capacity(merged.len());
    for (ts, tot, model) in merged.into_values() {
        all_events.push((ts, tot));
        if ts >= cutoff_hist {
            *daily.entry(day_key(ts)).or_insert(0) += tot;
        }
        last_act = Some(last_act.map_or(ts, |l| l.max(ts)));
        if cutoff.map_or(true, |c| ts >= c) {
            total_tokens += tot;
            let fam = normalize_model("claude", &model);
            *models.entry(fam.to_string()).or_insert(0) += tot;
        }
    }

    // If Orca recorded a 5h reset that passed within the last 5h, anchor the block after it.
    let orca_c5_reset = orca
        .get("claude")
        .and_then(|(r5, _)| r5.as_ref())
        .and_then(|r| r.resets_at)
        .filter(|r| now_ts - 5 * 3600 < *r && *r <= now_ts);
    let events_for_5h: Vec<(i64, u64)> = match orca_c5_reset {
        Some(r) => all_events.iter().copied().filter(|(ts, _)| *ts >= r).collect(),
        None => all_events.clone(),
    };
    let (mut w5, mut resets_5h_at) = compute_fixed_window(&events_for_5h, 5 * 3600, now_ts, true);
    let (mut w7, mut resets_7d_at) = compute_fixed_window(&all_events, 7 * 86400, now_ts, true);
    let mut avail_5h_pct = None;
    let mut avail_7d_pct = None;
    let mut limit_5h_is_live = false;
    let mut limit_7d_is_live = false;

    // Project the ~/.claude.json reading onto `now` (Claude Code only refreshes it while running).
    let mut base_5h_ts = 0i64;
    let mut base_7d_ts = 0i64;
    if let Some(cu) = cached_util {
        for (is_5h, win) in [(true, cu.five_hour), (false, cu.seven_day)] {
            let Some(w) = win else { continue };
            if w.resets_at.is_none() {
                continue;
            }
            let (tag, win_secs, default_cap, recurring) = if is_5h {
                ("5h", 5 * 3600, caps.claude_5h_m * 1_000_000.0, false)
            } else {
                ("7d", 7 * 86400, caps.claude_7d_m * 1_000_000.0, true)
            };
            let cap = calibrated_cap(
                "claude", tag, &all_events, win_secs, now_ts, fetched_ts, w.pct, w.resets_at, default_cap,
            );
            let Some((used, r_at, live, win_tok)) = project_quota_reading(
                &all_events, win_secs, now_ts, fetched_ts, w.pct, w.resets_at, cap, recurring, true,
            ) else {
                continue;
            };
            let live = live && fetched_exact;
            let avail = Some((100.0 - used).clamp(0.0, 100.0) as f32);
            if is_5h {
                avail_5h_pct = avail;
                limit_5h_is_live = live;
                resets_5h_at = r_at;
                w5 = win_tok;
                base_5h_ts = fetched_ts;
            } else {
                avail_7d_pct = avail;
                limit_7d_is_live = live;
                resets_7d_at = r_at;
                w7 = win_tok;
                base_7d_ts = fetched_ts;
            }
        }
    }

    let mut summary = AgentSummary {
        agent: "claude".into(),
        display_name: "Claude".into(),
        tier: detect_claude_tier(home),
        logo_kind: "claude".into(),
        accent_rgb: [224, 122, 95],
        total_tokens,
        window_5h_tokens: w5,
        window_7d_tokens: w7,
        avail_5h_pct,
        avail_7d_pct,
        limit_5h_is_live,
        limit_7d_is_live,
        resets_5h_at,
        resets_7d_at,
        as_of_5h: if fetched_exact { base_5h_ts } else { 0 },
        as_of_7d: if fetched_exact { base_7d_ts } else { 0 },
        last_activity: last_act,
        model_usage: finalize_models("claude", &models),
        daily_tokens: daily,
    };
    let caps_live = (caps.claude_5h_m * 1_000_000.0, caps.claude_7d_m * 1_000_000.0);
    apply_live_overrides(
        &mut summary, now_ts, orca, live_cli, (base_5h_ts, base_7d_ts), &all_events, caps_live, true, true,
    );
    // Fallback (mirror of Python `_apply_custom_limits`): tokens / default cap only when no reading.
    if summary.avail_5h_pct.is_none() {
        summary.avail_5h_pct = pct_from_cap(summary.window_5h_tokens, caps.claude_5h_m);
    }
    if summary.avail_7d_pct.is_none() {
        summary.avail_7d_pct = pct_from_cap(summary.window_7d_tokens, caps.claude_7d_m);
    }
    summary
}

/// Codex rollout -> (events, latest rate-limit reading with its time). Token totals are
/// cumulative; a drop (new session in the same file) re-baselines like Python.
fn parse_codex_rollout(path: &Path) -> (Vec<Ev>, Option<(i64, Value)>) {
    cached_parse("codex", path, || {
        let mut events: Vec<Ev> = Vec::new();
        let mut file_rl: Option<(i64, Value)> = None;
        let Ok(file) = fs::File::open(path) else {
            return (events, file_rl);
        };
        let mtime = file_mtime(path);
        let mut prev_total = 0u64;
        let mut cur_model = String::new();
        for line in BufReader::new(file).lines().flatten() {
            if !line.contains("\"token_count\"")
                && !line.contains("\"turn_context\"")
                && !line.contains("\"token_usage_record\"")
            {
                continue;
            }
            let Ok(v) = serde_json::from_str::<Value>(&line) else {
                continue;
            };
            let top_type = v.get("type").and_then(Value::as_str).unwrap_or("");
            let Some(payload) = v.get("payload").filter(|p| p.is_object()) else {
                continue;
            };
            if top_type == "turn_context" || top_type == "token_usage_record" {
                if let Some(m) = payload.get("model").and_then(Value::as_str) {
                    cur_model = m.to_string();
                    if top_type == "turn_context" {
                        continue;
                    }
                }
            }
            let ptype = payload.get("type").and_then(Value::as_str);
            if ptype == Some("turn_context") {
                if let Some(m) = payload.get("model").and_then(Value::as_str) {
                    cur_model = m.to_string();
                    continue;
                }
            }
            if ptype != Some("token_count") {
                continue;
            }
            if let Some(rl) = payload.get("rate_limits") {
                if rl.get("primary").map_or(false, |x| !x.is_null()) || rl.get("secondary").map_or(false, |x| !x.is_null()) {
                    // Remember when the reading was taken (resets_in_seconds + projection).
                    let exact = parse_ts(v.get("timestamp"));
                    let mut rl = rl.clone();
                    if let Some(obj) = rl.as_object_mut() {
                        obj.insert("_exact".into(), Value::Bool(exact.is_some()));
                    }
                    file_rl = Some((exact.unwrap_or(mtime), rl));
                }
            }
            let Some(tot_obj) = payload.get("info").and_then(|i| i.get("total_token_usage")) else {
                continue;
            };
            let cur_tot = match val_u64(tot_obj.get("total_tokens")) {
                0 => val_u64(tot_obj.get("input_tokens")) + val_u64(tot_obj.get("output_tokens")),
                t => t,
            };
            if cur_tot <= prev_total {
                // Equal: no new usage. Lower: counters restarted -> new baseline.
                prev_total = cur_tot;
                continue;
            }
            let delta = cur_tot - prev_total;
            prev_total = cur_tot;
            let ts = parse_ts(v.get("timestamp")).unwrap_or(mtime);
            events.push((ts, delta, cur_model.clone()));
        }
        (events, file_rl)
    })
}

/// SQLite `updated_at` may be stored as seconds, milliseconds or ISO text.
fn sql_ts(v: rusqlite::types::Value) -> i64 {
    match v {
        rusqlite::types::Value::Integer(i) => parse_ts(Some(&Value::from(i))).unwrap_or(0),
        rusqlite::types::Value::Real(f) => parse_ts(Some(&Value::from(f))).unwrap_or(0),
        rusqlite::types::Value::Text(s) => parse_ts(Some(&Value::from(s))).unwrap_or(0),
        _ => 0,
    }
}

fn collect_openai(
    home: &Path,
    now_ts: i64,
    cutoff: Option<i64>,
    cutoff_5h: i64,
    cutoff_7d: i64,
    cutoff_hist: i64,
    orca: &LiveQuotaMap,
    live_cli: &LiveQuotaMap,
) -> AgentSummary {
    let mut total_tokens = 0u64;
    let mut w5 = 0u64;
    let mut w7 = 0u64;
    let mut all_events: Vec<(i64, u64)> = Vec::new();
    let mut last_act: Option<i64> = None;
    let mut models: HashMap<String, u64> = HashMap::new();
    let mut daily: HashMap<String, u64> = HashMap::new();
    let mut seen_ids: HashSet<String> = HashSet::new();
    let mut latest_rl: Option<(i64, Value)> = None;
    let codex_dir = home.join(".codex");

    let mut add_event = |ts: i64, tok: u64, model: &str, all: &mut Vec<(i64, u64)>| {
        all.push((ts, tok));
        if ts >= cutoff_5h {
            w5 += tok;
        }
        if ts >= cutoff_7d {
            w7 += tok;
        }
        if ts >= cutoff_hist {
            *daily.entry(day_key(ts)).or_insert(0) += tok;
        }
        last_act = Some(last_act.map_or(ts, |l| l.max(ts)));
        if cutoff.map_or(true, |c| ts >= c) {
            total_tokens += tok;
            let fam = normalize_model("codex", model);
            *models.entry(fam.to_string()).or_insert(0) += tok;
        }
    };

    for sub in ["sessions", "archived_sessions"] {
        let dir = codex_dir.join(sub);
        if !dir.exists() {
            continue;
        }
        for entry in WalkDir::new(&dir).into_iter().flatten() {
            let path = entry.path();
            if path.extension().and_then(|e| e.to_str()) != Some("jsonl") {
                continue;
            }
            if let Some(stem) = path.file_stem().and_then(|s| s.to_str()) {
                if stem.len() >= 36 {
                    seen_ids.insert(stem[stem.len() - 36..].to_lowercase());
                }
            }
            let (events, file_rl) = parse_codex_rollout(path);
            for (ts, tok, model) in &events {
                add_event(*ts, *tok, model, &mut all_events);
            }
            if let Some((rl_ts, rl)) = file_rl {
                if latest_rl.as_ref().map_or(true, |(t, _)| rl_ts > *t) {
                    latest_rl = Some((rl_ts, rl));
                }
            }
        }
    }

    // Threads whose rollout file is gone, from the newest state_*.sqlite.
    if let Ok(rd) = fs::read_dir(&codex_dir) {
        let mut dbs: Vec<PathBuf> = rd
            .flatten()
            .map(|e| e.path())
            .filter(|p| {
                p.file_name()
                    .and_then(|n| n.to_str())
                    .map(|n| n.starts_with("state_") && n.ends_with(".sqlite"))
                    .unwrap_or(false)
            })
            .collect();
        dbs.sort();
        if let Some(db_path) = dbs.last() {
            if let Ok(con) = Connection::open_with_flags(db_path, OpenFlags::SQLITE_OPEN_READ_ONLY) {
                if let Ok(mut stmt) =
                    con.prepare("SELECT id, updated_at, tokens_used, model FROM threads WHERE tokens_used > 0")
                {
                    if let Ok(rows) = stmt.query_map([], |row| {
                        Ok((
                            row.get::<_, String>(0).unwrap_or_default(),
                            sql_ts(row.get::<_, rusqlite::types::Value>(1).unwrap_or(rusqlite::types::Value::Null)),
                            row.get::<_, i64>(2).unwrap_or(0).max(0) as u64,
                            row.get::<_, Option<String>>(3).unwrap_or(None).unwrap_or_default(),
                        ))
                    }) {
                        for (id, ts, tok, model) in rows.flatten() {
                            if seen_ids.contains(&id.to_lowercase()) || tok == 0 {
                                continue;
                            }
                            // Part of the projection too (its whole total is dated at its last update).
                            add_event(ts, tok, &model, &mut all_events);
                        }
                    }
                }
            }
        }
    }

    let rl_ts = latest_rl.as_ref().map(|(t, _)| *t).unwrap_or(0);
    let rl_exact_any = latest_rl.as_ref().and_then(|(_, rl)| rl.get("_exact").and_then(Value::as_bool)).unwrap_or(false);
    CODEX_READING_TS.store(if rl_exact_any { rl_ts } else { 0 }, std::sync::atomic::Ordering::Relaxed);
    let mut avail_5h = None;
    let mut avail_7d = None;
    let mut live_5h = false;
    let mut live_7d = false;
    let mut resets_5h = None;
    let mut resets_7d = None;
    let mut base_5h_ts = 0i64;
    let mut base_7d_ts = 0i64;
    let mut codex_exact = false;
    if let Some((_, rl)) = latest_rl {
        let rl_exact = rl.get("_exact").and_then(Value::as_bool).unwrap_or(false);
        for (key, default_secs) in [("primary", 5 * 3600), ("secondary", 7 * 86400)] {
            let Some(win) = rl.get(key) else { continue };
            let Some(used) = win.get("used_percent").and_then(Value::as_f64) else {
                continue;
            };
            let win_secs = win
                .get("window_minutes")
                .and_then(Value::as_f64)
                .map(|m| (m * 60.0) as i64)
                .filter(|s| *s > 0)
                .unwrap_or(default_secs);
            // Map by window length, not key name: some plans report the weekly window as
            // "primary" (window_minutes = 10080), which must not land in the 5h bar.
            let is_5h = win_secs < 86400;
            let r_at = parse_ts(win.get("resets_at")).or_else(|| {
                win.get("resets_in_seconds")
                    .and_then(Value::as_f64)
                    .filter(|_| rl_ts > 0)
                    .map(|secs| rl_ts + secs as i64)
            });
            let tag = if is_5h { "5h" } else { "7d" };
            let cap = calibrated_cap("codex", tag, &all_events, win_secs, now_ts, rl_ts, Some(used), r_at, 0.0);
            let Some((u, r, live, win_tok)) = project_quota_reading(
                &all_events, win_secs, now_ts, rl_ts, Some(used), r_at, cap, false, false,
            ) else {
                continue;
            };
            let live = live && rl_exact;
            codex_exact = rl_exact;
            let avail = Some((100.0 - u).clamp(0.0, 100.0) as f32);
            if is_5h {
                avail_5h = avail;
                live_5h = live;
                resets_5h = r;
                w5 = win_tok;
                base_5h_ts = rl_ts;
            } else {
                avail_7d = avail;
                live_7d = live;
                resets_7d = r;
                w7 = win_tok;
                base_7d_ts = rl_ts;
            }
        }
    }

    let mut summary = AgentSummary {
        agent: "codex".into(),
        display_name: "OpenAI".into(),
        tier: detect_openai_tier(home),
        logo_kind: "openai".into(),
        accent_rgb: [16, 163, 127],
        total_tokens,
        window_5h_tokens: w5,
        window_7d_tokens: w7,
        avail_5h_pct: avail_5h,
        avail_7d_pct: avail_7d,
        limit_5h_is_live: live_5h,
        limit_7d_is_live: live_7d,
        resets_5h_at: resets_5h,
        resets_7d_at: resets_7d,
        as_of_5h: if codex_exact { base_5h_ts } else { 0 },
        as_of_7d: if codex_exact { base_7d_ts } else { 0 },
        last_activity: last_act,
        model_usage: finalize_models("codex", &models),
        daily_tokens: daily,
    };
    apply_live_overrides(
        &mut summary, now_ts, orca, live_cli, (base_5h_ts, base_7d_ts), &all_events, (0.0, 0.0), false, false,
    );
    if summary.avail_5h_pct.is_none() && summary.window_5h_tokens == 0 {
        summary.avail_5h_pct = Some(100.0);
        summary.limit_5h_is_live = false; // no server reading: an inference, not live
        summary.resets_5h_at = None;
    }
    if summary.avail_7d_pct.is_none() && summary.window_7d_tokens == 0 {
        summary.avail_7d_pct = Some(100.0);
        summary.limit_7d_is_live = false;
        summary.resets_7d_at = None;
    }
    summary
}

/// Gemini CLI chat session (`~/.gemini/tmp/*/chats/session-*.{json,jsonl}`) -> events.
/// Cached tokens are a subset of input, so the fallback total does not add them again.
fn parse_gemini_chat_file(path: &Path) -> Vec<Ev> {
    cached_parse("gemini_chat", path, || {
        let mtime = file_mtime(path);
        let mut by_msg: HashMap<String, Ev> = HashMap::new();
        let mut ingest = |m: &Value, fallback_key: String| {
            let Some(tokens) = m.get("tokens").filter(|t| t.is_object()) else {
                return;
            };
            let total = match val_u64(tokens.get("total")) {
                0 => {
                    val_u64(tokens.get("input"))
                        + val_u64(tokens.get("output"))
                        + val_u64(tokens.get("thoughts"))
                        + val_u64(tokens.get("tool"))
                }
                t => t,
            };
            if total == 0 {
                return;
            }
            let ts = parse_ts(m.get("timestamp")).unwrap_or(mtime);
            let key = m
                .get("id")
                .and_then(Value::as_str)
                .map(str::to_string)
                .unwrap_or(fallback_key);
            let model = m.get("model").and_then(Value::as_str).unwrap_or("").to_string();
            if by_msg.get(&key).map_or(true, |e| total >= e.1) {
                by_msg.insert(key, (ts, total, model));
            }
        };
        let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("").to_string();
        if path.extension().and_then(|e| e.to_str()) == Some("json") {
            if let Ok(text) = fs::read_to_string(path) {
                if let Ok(v) = serde_json::from_str::<Value>(&text) {
                    if let Some(msgs) = v.get("messages").and_then(Value::as_array) {
                        for (idx, m) in msgs.iter().enumerate() {
                            ingest(m, format!("{}:{}", name, idx));
                        }
                    }
                }
            }
        } else if let Ok(file) = fs::File::open(path) {
            for (idx, line) in BufReader::new(file).lines().flatten().enumerate() {
                if !line.contains("\"tokens\"") {
                    continue;
                }
                let Ok(obj) = serde_json::from_str::<Value>(&line) else {
                    continue;
                };
                if obj.get("tokens").is_some() {
                    ingest(&obj, format!("{}:{}", name, idx));
                } else if let Some(msgs) = obj.get("$set").and_then(|s| s.get("messages")).and_then(Value::as_array) {
                    for (j, m) in msgs.iter().enumerate() {
                        ingest(m, format!("{}:{}:{}", name, idx, j));
                    }
                }
            }
        }
        by_msg.into_values().collect()
    })
}

/// Antigravity / agy transcript (`~/.gemini/antigravity*/brain/*/transcript.jsonl`) -> events.
fn parse_antigravity_transcript(path: &Path) -> Vec<Ev> {
    cached_parse("antigravity", path, || {
        let mut by_step: HashMap<String, Ev> = HashMap::new();
        let Ok(file) = fs::File::open(path) else {
            return Vec::new();
        };
        let mtime = file_mtime(path);
        for (idx, line) in BufReader::new(file).lines().flatten().enumerate() {
            if !line.contains("\"input_tokens\"") && !line.contains("\"output_tokens\"") {
                continue;
            }
            let Ok(v) = serde_json::from_str::<Value>(&line) else {
                continue;
            };
            let tot = val_u64(v.get("input_tokens")) + val_u64(v.get("cache_read_tokens")) + val_u64(v.get("output_tokens"));
            if tot == 0 {
                continue;
            }
            let ts = parse_ts(v.get("created_at")).unwrap_or(mtime);
            let model = v.get("model").and_then(Value::as_str).unwrap_or("").to_string();
            let key = v
                .get("step_index")
                .and_then(Value::as_i64)
                .map(|s| s.to_string())
                .unwrap_or_else(|| idx.to_string());
            if by_step.get(&key).map_or(true, |e| tot >= e.1) {
                by_step.insert(key, (ts, tot, model));
            }
        }
        by_step.into_values().collect()
    })
}

#[allow(clippy::too_many_arguments)]
fn collect_google(
    home: &Path,
    now_ts: i64,
    cutoff: Option<i64>,
    _cutoff_5h: i64,
    _cutoff_7d: i64,
    cutoff_hist: i64,
    caps: &CustomCaps,
    orca: &LiveQuotaMap,
    live_cli: &LiveQuotaMap,
) -> AgentSummary {
    let mut total_tokens = 0u64;
    let mut last_act: Option<i64> = None;
    let mut models: HashMap<String, u64> = HashMap::new();
    let mut daily: HashMap<String, u64> = HashMap::new();
    let mut all_events: Vec<(i64, u64)> = Vec::new();

    let gemini_root = home.join(".gemini");
    let mut files: Vec<(bool, PathBuf)> = Vec::new();
    // 1) Gemini CLI chat sessions.
    let tmp_dir = gemini_root.join("tmp");
    if tmp_dir.exists() {
        for entry in WalkDir::new(&tmp_dir).into_iter().flatten() {
            let p = entry.path();
            let name = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
            let ext = p.extension().and_then(|e| e.to_str()).unwrap_or("");
            if p.is_file() && name.starts_with("session-") && (ext == "json" || ext == "jsonl") {
                files.push((true, p.to_path_buf()));
            }
        }
    }
    // 2) Antigravity / agy transcripts.
    for sub in ["antigravity-cli", "antigravity"] {
        let brain = gemini_root.join(sub).join("brain");
        if !brain.exists() {
            continue;
        }
        for entry in WalkDir::new(&brain).into_iter().flatten() {
            if entry.path().file_name().and_then(|n| n.to_str()) == Some("transcript.jsonl") {
                files.push((false, entry.path().to_path_buf()));
            }
        }
    }
    for (is_chat, path) in files {
        let events = if is_chat { parse_gemini_chat_file(&path) } else { parse_antigravity_transcript(&path) };
        for (ts, tot, model) in events {
            all_events.push((ts, tot));
            if ts >= cutoff_hist {
                *daily.entry(day_key(ts)).or_insert(0) += tot;
            }
            last_act = Some(last_act.map_or(ts, |l| l.max(ts)));
            if cutoff.map_or(true, |c| ts >= c) {
                total_tokens += tot;
                let fam = normalize_model("gemini", &model);
                *models.entry(fam.to_string()).or_insert(0) += tot;
            }
        }
    }

    let (w5, resets_5h_at) = compute_fixed_window(&all_events, 5 * 3600, now_ts, false);
    let (w7, resets_7d_at) = compute_fixed_window(&all_events, 7 * 86400, now_ts, false);

    let mut summary = AgentSummary {
        agent: "gemini".into(),
        display_name: "Google AI".into(),
        tier: detect_google_tier(home),
        logo_kind: "google".into(),
        accent_rgb: [76, 139, 245],
        total_tokens,
        window_5h_tokens: w5,
        window_7d_tokens: w7,
        avail_5h_pct: None,
        avail_7d_pct: None,
        limit_5h_is_live: false,
        limit_7d_is_live: false,
        resets_5h_at,
        resets_7d_at,
        as_of_5h: 0,
        as_of_7d: 0,
        last_activity: last_act,
        model_usage: finalize_models("gemini", &models),
        daily_tokens: daily,
    };
    let caps_live = (caps.google_5h_m * 1_000_000.0, caps.google_7d_m * 1_000_000.0);
    apply_live_overrides(&mut summary, now_ts, orca, live_cli, (0, 0), &all_events, caps_live, false, false);
    if summary.avail_5h_pct.is_none() {
        summary.avail_5h_pct = pct_from_cap(summary.window_5h_tokens, caps.google_5h_m);
    }
    if summary.avail_7d_pct.is_none() {
        summary.avail_7d_pct = pct_from_cap(summary.window_7d_tokens, caps.google_7d_m);
    }
    summary
}

// ---------------------------------------------------------------------------------------------
// Best-effort additional providers (mirror of Python `_collect_generic_json_provider`).
// ---------------------------------------------------------------------------------------------

/// Number with an optional k / M suffix, as Aider prints it ("4.4k", "154", "1.2M").
fn aider_number(num: &str, suffix: &str) -> u64 {
    let Ok(v) = num.parse::<f64>() else { return 0 };
    let scale = match suffix.to_ascii_lowercase().as_str() {
        "k" => 1_000.0,
        "m" => 1_000_000.0,
        _ => 1.0,
    };
    (v * scale).round().max(0.0) as u64
}

/// Aider `.aider.chat.history.md`: `> Tokens: 4.4k sent, 2.1k cache write, 3.3k cache hit, 154
/// received. Cost: ...`, dated at the preceding `# aider chat started at` header (local time).
fn parse_aider_history(path: &Path) -> Vec<Ev> {
    let Ok(text) = fs::read_to_string(path) else {
        return Vec::new();
    };
    let mtime = file_mtime(path);
    let mut session_ts = mtime;
    let mut out = Vec::new();
    for line in text.lines() {
        let t = line.trim();
        if let Some(rest) = t.strip_prefix('#').map(str::trim).and_then(|r| r.strip_prefix("aider chat started at")) {
            let stamp = rest.trim();
            let stamp = stamp.get(..19).unwrap_or(stamp).replace('T', " ");
            session_ts = chrono::NaiveDateTime::parse_from_str(&stamp, "%Y-%m-%d %H:%M:%S")
                .ok()
                .and_then(|dt| Local.from_local_datetime(&dt).single())
                .map(|dt| dt.timestamp())
                .unwrap_or(mtime);
            continue;
        }
        let Some(pos) = t.find("Tokens:") else { continue };
        let body = &t[pos + "Tokens:".len()..];
        let body = body.split("Cost:").next().unwrap_or(body);
        let (mut sent, mut received) = (0u64, 0u64);
        for part in body.split(',') {
            let part = part.trim().trim_end_matches('.').trim();
            let mut it = part.splitn(2, ' ');
            let (Some(numtok), Some(kind)) = (it.next(), it.next()) else { continue };
            let split = numtok.find(|c: char| !(c.is_ascii_digit() || c == '.')).unwrap_or(numtok.len());
            let n = aider_number(&numtok[..split], &numtok[split..]);
            match kind.trim().to_ascii_lowercase().as_str() {
                "sent" => sent += n,
                "received" => received += n,
                _ => {}
            }
        }
        if sent + received > 0 {
            out.push((session_ts, sent + received, String::new()));
        }
    }
    out
}

fn parse_generic_file(path: &Path) -> Vec<Ev> {
    cached_parse("generic", path, || {
        if path.extension().and_then(|e| e.to_str()) == Some("md") {
            return parse_aider_history(path);
        }
        let Ok(text) = fs::read_to_string(path) else {
            return Vec::new();
        };
        let lower = text.to_lowercase();
        if !lower.contains("token") && !lower.contains("usage") {
            return Vec::new();
        }
        let mtime = file_mtime(path);
        let mut out = Vec::new();
        for line in text.lines() {
            if !line.to_lowercase().contains("token") {
                continue;
            }
            let Ok(obj) = serde_json::from_str::<Value>(line) else { continue };
            if !obj.is_object() {
                continue;
            }
            let usage = obj.get("usage").filter(|u| u.is_object()).unwrap_or(&obj);
            let inp = match val_u64(usage.get("input_tokens")) {
                0 => val_u64(usage.get("prompt_tokens")),
                n => n,
            };
            let outp = match val_u64(usage.get("output_tokens")) {
                0 => val_u64(usage.get("completion_tokens")),
                n => n,
            };
            let tot = match val_u64(usage.get("total_tokens")) {
                0 => inp + outp,
                n => n,
            };
            if tot == 0 {
                continue;
            }
            let ts = parse_ts(obj.get("timestamp").or_else(|| obj.get("created_at"))).unwrap_or(mtime);
            let model = obj.get("model").and_then(Value::as_str).unwrap_or("Default").to_string();
            out.push((ts, tot, model));
        }
        out
    })
}

/// (agent, display name, accent, roots relative to home) — same table as Python.
const GENERIC_PROVIDERS: [(&str, &str, [u8; 3], &[&[&str]]); 4] = [
    ("opencode", "OpenCode", [139, 92, 246], &[&[".local", "share", "opencode"], &[".opencode"]]),
    ("copilot", "GitHub Copilot", [110, 64, 201], &[&[".copilot"], &[".config", "github-copilot"]]),
    ("cursor", "Cursor", [6, 182, 212], &[&[".cursor", "chats"], &[".cursor", "projects"]]),
    ("aider", "Aider", [34, 197, 94], &[&[".aider.chat.history.md"], &[".aider"]]),
];

fn collect_generic(
    home: &Path,
    agent: &str,
    display_name: &str,
    accent_rgb: [u8; 3],
    rels: &[&[&str]],
    cutoff: Option<i64>,
    cutoff_5h: i64,
    cutoff_7d: i64,
    cutoff_hist: i64,
) -> Option<AgentSummary> {
    let mut files: Vec<PathBuf> = Vec::new();
    for rel in rels {
        let root = rel.iter().fold(home.to_path_buf(), |p, part| p.join(part));
        if root.is_file() {
            files.push(root);
        } else if root.is_dir() {
            for entry in WalkDir::new(&root).into_iter().flatten() {
                let ext = entry.path().extension().and_then(|e| e.to_str()).unwrap_or("");
                if entry.path().is_file() && (ext == "json" || ext == "jsonl") {
                    files.push(entry.path().to_path_buf());
                }
            }
        }
    }
    if files.is_empty() {
        return None;
    }
    // Newest 200 files.
    files.sort_by_key(|p| std::cmp::Reverse(file_stamp(p).map(|s| s.0).unwrap_or(0)));
    files.truncate(200);

    let (mut total, mut w5, mut w7) = (0u64, 0u64, 0u64);
    let (mut oldest_5h, mut oldest_7d): (Option<i64>, Option<i64>) = (None, None);
    let mut last_act: Option<i64> = None;
    let mut models: HashMap<String, u64> = HashMap::new();
    let mut daily: HashMap<String, u64> = HashMap::new();
    for path in &files {
        for (ts, tot, model) in parse_generic_file(path) {
            if ts >= cutoff_5h {
                w5 += tot;
                oldest_5h = Some(oldest_5h.map_or(ts, |o| o.min(ts)));
            }
            if ts >= cutoff_7d {
                w7 += tot;
                oldest_7d = Some(oldest_7d.map_or(ts, |o| o.min(ts)));
            }
            if ts >= cutoff_hist {
                *daily.entry(day_key(ts)).or_insert(0) += tot;
            }
            last_act = Some(last_act.map_or(ts, |l| l.max(ts)));
            if cutoff.map_or(true, |c| ts >= c) {
                total += tot;
                let name = if model.is_empty() { "Default".to_string() } else { model };
                *models.entry(name).or_insert(0) += tot;
            }
        }
    }
    if w7 == 0 && total == 0 {
        return None;
    }
    let mut model_usage: Vec<(String, u64)> = models.into_iter().collect();
    model_usage.sort_by(|a, b| b.1.cmp(&a.1));
    Some(AgentSummary {
        agent: agent.into(),
        display_name: display_name.into(),
        tier: "CLI".into(),
        logo_kind: agent.into(),
        accent_rgb,
        total_tokens: total,
        window_5h_tokens: w5,
        window_7d_tokens: w7,
        avail_5h_pct: None,
        avail_7d_pct: None,
        limit_5h_is_live: false,
        limit_7d_is_live: false,
        resets_5h_at: oldest_5h.map(|o| o + 5 * 3600),
        resets_7d_at: oldest_7d.map(|o| o + 7 * 86400),
        as_of_5h: 0,
        as_of_7d: 0,
        last_activity: last_act,
        model_usage,
        daily_tokens: daily,
    })
}

#[derive(Clone, Debug)]
pub struct LiveQuotaReading {
    pub rec_ts: i64,
    pub used_pct: f64,
    pub resets_at: Option<i64>,
}

pub type LiveQuotaMap = HashMap<String, (Option<LiveQuotaReading>, Option<LiveQuotaReading>)>;

fn find_orca_readings_path(home: &Path) -> Option<PathBuf> {
    let mut candidates = Vec::new();
    #[cfg(target_os = "windows")]
    {
        if let Ok(appdata) = std::env::var("APPDATA") {
            candidates.push(PathBuf::from(appdata).join("orca").join("orca-usage-readings.json"));
        }
        candidates.push(
            home.join("AppData")
                .join("Roaming")
                .join("orca")
                .join("orca-usage-readings.json"),
        );
    }
    #[cfg(target_os = "macos")]
    {
        candidates.push(
            home.join("Library")
                .join("Application Support")
                .join("orca")
                .join("orca-usage-readings.json"),
        );
    }
    #[cfg(all(not(target_os = "windows"), not(target_os = "macos")))]
    {
        if let Ok(xdg) = std::env::var("XDG_CONFIG_HOME") {
            candidates.push(PathBuf::from(xdg).join("orca").join("orca-usage-readings.json"));
        }
        candidates.push(home.join(".config").join("orca").join("orca-usage-readings.json"));
    }
    candidates.into_iter().find(|p| p.is_file())
}

fn read_orca_quota_cache(home: &Path) -> LiveQuotaMap {
    match find_orca_readings_path(home) {
        Some(path) => read_orca_file(&path),
        None => HashMap::new(),
    }
}

/// Reads only [recorded time, used %, reset time] per series from an Orca readings file.
fn read_orca_file(path: &Path) -> LiveQuotaMap {
    let mut out: LiveQuotaMap = HashMap::new();
    let Ok(text) = fs::read_to_string(path) else {
        return out;
    };
    let Ok(v) = serde_json::from_str::<Value>(&text) else {
        return out;
    };
    let Some(series) = v.get("series").and_then(Value::as_object) else {
        return out;
    };
    for (key, entry) in series {
        let Some(pts) = entry.get("points").and_then(Value::as_array) else {
            continue;
        };
        let Some(last) = pts.last().and_then(Value::as_array) else {
            continue;
        };
        if last.len() < 2 {
            continue;
        }
        let parts: Vec<&str> = key.split('|').collect();
        if parts.len() < 4 {
            continue;
        }
        let prov = parts[1].trim().to_lowercase();
        let bucket = parts[3].trim().to_lowercase();
        let (agent, is_5h) = match (prov.as_str(), bucket.as_str()) {
            ("claude", "session") => ("claude", true),
            ("claude", "weekly") => ("claude", false),
            ("antigravity", "gemini-5h") => ("gemini", true),
            ("antigravity", "gemini-weekly") => ("gemini", false),
            ("codex", "session") => ("codex", true),
            ("codex", "weekly") => ("codex", false),
            _ => continue,
        };
        let rec_ts = parse_ts(last.first()).unwrap_or(0);
        // A point without a percentage is skipped (it is not "0% used").
        let Some(used_pct) = last.get(1).and_then(Value::as_f64) else {
            continue;
        };
        let used_pct = used_pct.clamp(0.0, 100.0);
        let resets_at = last.get(2).and_then(|x| parse_ts(Some(x)));
        let rd = LiveQuotaReading {
            rec_ts,
            used_pct,
            resets_at,
        };
        let slot = out.entry(agent.to_string()).or_insert((None, None));
        let target = if is_5h { &mut slot.0 } else { &mut slot.1 };
        if target.as_ref().map_or(true, |prev| rd.rec_ts >= prev.rec_ts) {
            *target = Some(rd);
        }
    }
    out
}

/// Appends a warning to `<config dir>/token_meter/token_meter.log` (the Rust counterpart of the
/// Python app's token_meter.log). The file is restarted once it passes 256 KB.
pub fn log_warning(msg: &str) {
    if cfg!(test) {
        return;
    }
    let Some(dir) = dirs::config_dir().map(|d| d.join("token_meter")) else {
        return;
    };
    let _ = fs::create_dir_all(&dir);
    let path = dir.join("token_meter.log");
    if fs::metadata(&path).map(|m| m.len() > 256 * 1024).unwrap_or(false) {
        let _ = fs::rename(&path, dir.join("token_meter.log.1"));
    }
    if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(&path) {
        let _ = std::io::Write::write_all(
            &mut f,
            format!("{} WARNING {}\n", Local::now().format("%Y-%m-%d %H:%M:%S"), msg).as_bytes(),
        );
    }
}

/// Runs `cmd`, returning its stdout if it exits successfully within `timeout`; a hung process is
/// killed (Python uses `subprocess.run(..., timeout=15)`).
fn run_with_timeout(mut cmd: Command, timeout: Duration) -> Option<String> {
    let cmd_name = cmd.get_program().to_owned();
    cmd.stdout(Stdio::piped()).stderr(Stdio::null()).stdin(Stdio::null());
    let mut child = cmd.spawn().ok()?;
    let mut stdout = child.stdout.take()?;
    let reader = std::thread::spawn(move || {
        let mut buf = String::new();
        let _ = std::io::Read::read_to_string(&mut stdout, &mut buf);
        buf
    });
    let deadline = Instant::now() + timeout;
    let status = loop {
        match child.try_wait() {
            Ok(Some(st)) => break Some(st),
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(100)),
            _ => {
                kill_tree(child.id());
                let _ = child.kill();
                let _ = child.wait();
                log_warning(&format!("{:?} did not finish within {:?} and was stopped", cmd_name, timeout));
                break None;
            }
        }
    };
    let out = reader.join().ok()?;
    status.filter(|st| st.success()).map(|_| out)
}

/// Ends a process and its children (Windows: taskkill /T, itself started without a window).
fn kill_tree(pid: u32) {
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        let mut tk = Command::new("taskkill");
        tk.args(["/PID", &pid.to_string(), "/T", "/F"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(0x08000000);
        let _ = tk.status();
    }
    #[cfg(not(target_os = "windows"))]
    let _ = pid;
}

// Opt-in Claude usage poll (online). Mirrors Python `poll_claude_usage`: Claude quota is shared
// with claude.ai, the desktop app and cloud sessions, which leave no local logs. Asks the usage
// endpoint Claude Code uses with Claude Code's own sign-in token. Read-only: the token is never
// stored, logged or refreshed, is passed to curl on stdin (not the command line), and goes only to
// api.anthropic.com.
pub const CLAUDE_USAGE_URL: &str = "https://api.anthropic.com/api/oauth/usage";
pub const CLAUDE_USAGE_BETA: &str = "oauth-2025-04-20";
pub const CLAUDE_POLL_MIN_SECS: i64 = 300;
pub const CLAUDE_POLL_FORCE_MIN_SECS: i64 = 60;
pub const CLAUDE_POLL_STALE_SECS: i64 = 540;
pub const CLAUDE_POLL_BACKOFF_SECS: i64 = 900;

/// Shared rule (Python & Rust `should_poll_usage`) for the opt-in Claude and OpenAI usage polls.
pub fn should_poll_usage(now_ts: i64, last_attempt_ts: i64, newest_reading_ts: i64, backoff_until: i64, force: bool) -> bool {
    if last_attempt_ts > 0 {
        let min_gap = if force { CLAUDE_POLL_FORCE_MIN_SECS } else { CLAUDE_POLL_MIN_SECS };
        if now_ts - last_attempt_ts < min_gap {
            return false;
        }
    }
    if force {
        return true;
    }
    if now_ts < backoff_until {
        return false;
    }
    newest_reading_ts <= 0 || now_ts - newest_reading_ts >= CLAUDE_POLL_STALE_SECS
}

/// Maps the usage response ({five_hour|seven_day: {utilization: 0-100, resets_at}}) to readings.
pub fn parse_claude_usage_response(v: &Value, now_ts: i64) -> (Option<LiveQuotaReading>, Option<LiveQuotaReading>) {
    let win = |k: &str| -> Option<LiveQuotaReading> {
        let w = v.get(k)?;
        let pct = w.get("utilization").and_then(Value::as_f64)?;
        Some(LiveQuotaReading { rec_ts: now_ts, used_pct: pct.clamp(0.0, 100.0), resets_at: parse_ts(w.get("resets_at")) })
    };
    (win("five_hour"), win("seven_day"))
}

/// Claude Code's access token from ~/.claude/.credentials.json, or None if missing or expired.
pub fn read_claude_oauth_token(home: &Path, now_ts: i64) -> Option<String> {
    let text = fs::read_to_string(home.join(".claude").join(".credentials.json")).ok()?;
    let v: Value = serde_json::from_str(&text).ok()?;
    let oa = v.get("claudeAiOauth")?;
    let token = oa.get("accessToken").and_then(Value::as_str).filter(|t| !t.is_empty())?;
    if let Some(exp) = oa.get("expiresAt").and_then(Value::as_f64) {
        if exp / 1000.0 <= (now_ts + 60) as f64 {
            return None; // expired: Claude Code renews it on its next run; never refreshed here
        }
    }
    Some(token.to_string())
}

/// Why `read_claude_oauth_token` found no usable token. Mirrors Python `claude_signin_issue`.
pub fn claude_signin_issue(home: &Path) -> PollIssue {
    let has = |oa: &Value, k: &str| oa.get(k).and_then(Value::as_str).map_or(false, |t| !t.is_empty());
    fs::read_to_string(home.join(".claude").join(".credentials.json"))
        .ok()
        .and_then(|t| serde_json::from_str::<Value>(&t).ok())
        .and_then(|v| v.get("claudeAiOauth").map(|oa| has(oa, "accessToken") && has(oa, "refreshToken")))
        .map_or(PollIssue::SignIn, |renewable| if renewable { PollIssue::Expired } else { PollIssue::SignIn })
}

/// Why the last Claude usage poll gave no reading.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum PollIssue {
    #[default]
    None,
    /// No renewable sign-in was found.
    SignIn,
    /// A sign-in is saved; only its short-lived access token ran out.
    Expired,
    Failed,
}

/// (badge text, tooltip) for a failing Claude usage poll. Mirrors Python `claude_poll_notice`.
/// Nothing is shown while a bar is live: Claude Code itself may have refreshed the reading.
pub fn claude_poll_notice(issue: PollIssue, has_live_reading: bool) -> Option<(&'static str, &'static str)> {
    if has_live_reading {
        return None;
    }
    match issue {
        PollIssue::None => None,
        PollIssue::SignIn => Some((
            "⚠ Sign-in needed",
            "Claude usage check is on, but no Claude Code sign-in was found. \
             Run claude in a terminal and sign in. Until then the bars are estimates.",
        )),
        PollIssue::Expired => Some((
            "⚠ Usage check paused",
            "Claude Code's short-lived access token has expired. \
             Claude Code renews it when you next use it. Until then the bars are estimates.",
        )),
        PollIssue::Failed => Some((
            "⚠ Usage check failed",
            "The last Claude usage check failed. It retries automatically; \
             until then the bars are estimates.",
        )),
    }
}

#[derive(Default)]
struct ClaudePollState {
    issue: PollIssue,
    /// Credentials file time at the last online attempt.
    cred_mtime: Option<std::time::SystemTime>,
    attempt_ts: i64,
    ok_ts: i64,
    backoff_until: i64,
    reading: Option<(Option<LiveQuotaReading>, Option<LiveQuotaReading>)>,
}

impl ClaudePollState {
    /// After a failed poll, a changed credentials file (new sign-in or renewed token) skips the wait.
    fn retry_now_if_signin_changed(&mut self, cred_mtime: Option<std::time::SystemTime>) {
        if self.issue == PollIssue::Failed && cred_mtime != self.cred_mtime {
            self.attempt_ts = 0;
            self.backoff_until = 0;
        }
    }
}

static CLAUDE_POLL: Mutex<Option<ClaudePollState>> = Mutex::new(None);

fn curl_get_json_with_headers(url: &str, headers: &str) -> Option<Value> {
    use std::io::Write;
    let mut cmd = Command::new("curl");
    // -H @- reads the headers (including the token) from stdin, so it never appears in the process list.
    cmd.args(["-fsS", "--max-time", "6", "-H", "@-", url]);
    cmd.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null());
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    let mut child = cmd.spawn().ok()?;
    {
        let mut stdin = child.stdin.take()?;
        let _ = stdin.write_all(headers.as_bytes());
    }
    let out = child.wait_with_output().ok()?;
    if !out.status.success() {
        log_warning(&format!("Claude usage poll failed: curl exit {:?}", out.status.code()));
        return None;
    }
    serde_json::from_slice(&out.stdout).ok()
}

/// Opt-in: polls Claude usage when local readings are stale. Returns true when a fresh reading was stored.
pub fn poll_claude_usage(force: bool) -> bool {
    let Some(home) = dirs::home_dir() else { return false };
    let now = chrono::Utc::now().timestamp();
    let cache_ts = read_claude_cached_utilization(&home).filter(|c| c.fetched_exact).map(|c| c.fetched_ts).unwrap_or(0);
    let cred_mtime = fs::metadata(home.join(".claude").join(".credentials.json")).and_then(|m| m.modified()).ok();
    let (attempt, ok, backoff) = {
        let mut g = CLAUDE_POLL.lock().unwrap_or_else(|e| e.into_inner());
        let s = g.get_or_insert_with(ClaudePollState::default);
        s.retry_now_if_signin_changed(cred_mtime);
        (s.attempt_ts, s.ok_ts, s.backoff_until)
    };
    if !should_poll_usage(now, attempt, cache_ts.max(ok), backoff, force) {
        return false;
    }
    let set = |f: &dyn Fn(&mut ClaudePollState)| {
        let mut g = CLAUDE_POLL.lock().unwrap_or_else(|e| e.into_inner());
        f(g.get_or_insert_with(ClaudePollState::default));
    };
    let Some(token) = read_claude_oauth_token(&home, now) else {
        // Only a local file was read, so no backoff: a new sign-in is noticed on the next refresh.
        let issue = claude_signin_issue(&home);
        if claude_poll_issue() != issue {
            // Log once, not on every refresh.
            log_warning(if issue == PollIssue::Expired {
                "Claude usage poll skipped: access token expired (Claude Code renews it on its next use)"
            } else {
                "Claude usage poll skipped: no Claude Code sign-in found"
            });
        }
        set(&|s| s.issue = issue);
        return false;
    };
    set(&|s| {
        s.attempt_ts = now;
        s.cred_mtime = cred_mtime;
    });
    let headers = format!(
        "Authorization: Bearer {}\nanthropic-beta: {}\nAccept: application/json\nUser-Agent: just-a-token-meter\n",
        token, CLAUDE_USAGE_BETA
    );
    let parsed = curl_get_json_with_headers(CLAUDE_USAGE_URL, &headers).map(|v| parse_claude_usage_response(&v, now));
    match parsed {
        Some(r) if r.0.is_some() || r.1.is_some() => {
            set(&|s| {
                s.reading = Some(r.clone());
                s.ok_ts = now;
                s.backoff_until = 0;
                s.issue = PollIssue::None;
            });
            true
        }
        _ => {
            set(&|s| {
                s.backoff_until = now + CLAUDE_POLL_BACKOFF_SECS;
                s.issue = PollIssue::Failed;
            });
            false
        }
    }
}

/// Why the last Claude usage poll gave no reading (`PollIssue::None` when it is fine).
pub fn claude_poll_issue() -> PollIssue {
    CLAUDE_POLL.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(|s| s.issue).unwrap_or_default()
}

/// The last polled Claude reading, if the poll is on and has succeeded.
pub fn claude_poll_reading() -> Option<(Option<LiveQuotaReading>, Option<LiveQuotaReading>)> {
    CLAUDE_POLL.lock().unwrap_or_else(|e| e.into_inner()).as_ref().and_then(|s| s.reading.clone())
}

/// Drops the last polled reading (used when the poll is switched off).
pub fn clear_claude_usage_poll() {
    let mut g = CLAUDE_POLL.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(s) = g.as_mut() {
        s.reading = None;
        s.ok_ts = 0;
        s.issue = PollIssue::None;
    }
}

// Opt-in OpenAI (Codex) usage poll. Mirrors Python `poll_openai_usage`: same rules as the Claude
// poll, using the Codex CLI's sign-in token from ~/.codex/auth.json (read-only, on curl's stdin).
pub const OPENAI_USAGE_URL: &str = "https://chatgpt.com/backend-api/wham/usage";

/// Newest exact rollout rate_limits time from collect_codex (gate for the OpenAI poll).
static CODEX_READING_TS: std::sync::atomic::AtomicI64 = std::sync::atomic::AtomicI64::new(0);
static OPENAI_POLL: Mutex<Option<ClaudePollState>> = Mutex::new(None);

fn base64url_decode(s: &str) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(s.len() * 3 / 4);
    let (mut buf, mut bits) = (0u32, 0u32);
    for c in s.bytes() {
        let v = match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'-' | b'+' => 62,
            b'_' | b'/' => 63,
            b'=' => break,
            _ => return None,
        } as u32;
        buf = (buf << 6) | v;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((buf >> bits) as u8);
            buf &= (1 << bits) - 1;
        }
    }
    Some(out)
}

/// The `exp` claim of a JWT (payload only, signature not checked).
fn jwt_exp(token: &str) -> Option<f64> {
    let parts: Vec<&str> = token.split('.').collect();
    if parts.len() != 3 {
        return None;
    }
    let v: Value = serde_json::from_slice(&base64url_decode(parts[1])?).ok()?;
    v.get("exp").and_then(Value::as_f64)
}

/// (access_token, account_id) from ~/.codex/auth.json, or None if missing, API-key only or expired.
pub fn read_codex_oauth_token(home: &Path, now_ts: i64) -> Option<(String, Option<String>)> {
    let text = fs::read_to_string(home.join(".codex").join("auth.json")).ok()?;
    let v: Value = serde_json::from_str(&text).ok()?;
    let tokens = v.get("tokens")?;
    let token = tokens.get("access_token").and_then(Value::as_str).map(str::trim).filter(|t| !t.is_empty())?;
    if let Some(exp) = jwt_exp(token) {
        if exp <= (now_ts + 60) as f64 {
            return None; // expired: the Codex CLI renews it on its next run; never refreshed here
        }
    }
    let acct = tokens.get("account_id").and_then(Value::as_str).map(str::trim).filter(|a| !a.is_empty()).map(String::from);
    Some((token.to_string(), acct))
}

/// Maps {rate_limit: {primary_window|secondary_window: {used_percent, limit_window_seconds, reset_at}}}
/// by window length (< 1 day = 5h bar), like rollout rate_limits.
pub fn parse_openai_usage_response(v: &Value, now_ts: i64) -> (Option<LiveQuotaReading>, Option<LiveQuotaReading>) {
    let rl = ["rate_limit", "rateLimit", "rate_limits", "rateLimits"].iter().find_map(|k| v.get(*k).filter(|x| x.is_object()));
    let Some(rl) = rl else { return (None, None) };
    let (mut h5, mut d7) = (None, None);
    for (keys, default_secs) in [(["primary_window", "primaryWindow", "primary"], 5 * 3600i64), (["secondary_window", "secondaryWindow", "secondary"], 7 * 86400)] {
        let Some(w) = keys.iter().find_map(|k| rl.get(*k).filter(|x| x.is_object())) else { continue };
        let Some(pct) = w.get("used_percent").or_else(|| w.get("usedPercent")).and_then(Value::as_f64) else { continue };
        let win_secs = w
            .get("limit_window_seconds")
            .or_else(|| w.get("limitWindowSeconds"))
            .and_then(Value::as_f64)
            .map(|x| x as i64)
            .filter(|x| *x > 0)
            .unwrap_or(default_secs);
        let reset = parse_ts(w.get("reset_at").or_else(|| w.get("resetAt")).or_else(|| w.get("resets_at")))
            .or_else(|| w.get("reset_after_seconds").and_then(Value::as_f64).map(|x| now_ts + x as i64));
        let r = Some(LiveQuotaReading { rec_ts: now_ts, used_pct: pct.clamp(0.0, 100.0), resets_at: reset });
        if win_secs < 86400 {
            h5 = r;
        } else {
            d7 = r;
        }
    }
    (h5, d7)
}

/// Opt-in: polls Codex usage when local readings are stale. Returns true when a fresh reading was stored.
pub fn poll_openai_usage(force: bool) -> bool {
    let Some(home) = dirs::home_dir() else { return false };
    let now = chrono::Utc::now().timestamp();
    let (attempt, ok, backoff) = {
        let g = OPENAI_POLL.lock().unwrap_or_else(|e| e.into_inner());
        g.as_ref().map(|s| (s.attempt_ts, s.ok_ts, s.backoff_until)).unwrap_or((0, 0, 0))
    };
    let newest = CODEX_READING_TS.load(std::sync::atomic::Ordering::Relaxed).max(ok);
    if !should_poll_usage(now, attempt, newest, backoff, force) {
        return false;
    }
    let set = |f: &dyn Fn(&mut ClaudePollState)| {
        let mut g = OPENAI_POLL.lock().unwrap_or_else(|e| e.into_inner());
        f(g.get_or_insert_with(ClaudePollState::default));
    };
    set(&|s| s.attempt_ts = now);
    let Some((token, acct)) = read_codex_oauth_token(&home, now) else {
        set(&|s| s.backoff_until = now + CLAUDE_POLL_BACKOFF_SECS);
        return false;
    };
    let mut headers = format!("Authorization: Bearer {}\nAccept: application/json\nUser-Agent: just-a-token-meter\n", token);
    if let Some(a) = acct {
        headers.push_str(&format!("ChatGPT-Account-Id: {}\n", a));
    }
    let parsed = curl_get_json_with_headers(OPENAI_USAGE_URL, &headers).map(|v| parse_openai_usage_response(&v, now));
    match parsed {
        Some(r) if r.0.is_some() || r.1.is_some() => {
            set(&|s| {
                s.reading = Some(r.clone());
                s.ok_ts = now;
                s.backoff_until = 0;
            });
            true
        }
        _ => {
            set(&|s| s.backoff_until = now + CLAUDE_POLL_BACKOFF_SECS);
            false
        }
    }
}

/// The last polled Codex reading, if the poll is on and has succeeded.
pub fn openai_poll_reading() -> Option<(Option<LiveQuotaReading>, Option<LiveQuotaReading>)> {
    OPENAI_POLL.lock().unwrap_or_else(|e| e.into_inner()).as_ref().and_then(|s| s.reading.clone())
}

/// Drops the last polled Codex reading (used when the poll is switched off).
pub fn clear_openai_usage_poll() {
    let mut g = OPENAI_POLL.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(s) = g.as_mut() {
        s.reading = None;
        s.ok_ts = 0;
    }
}

/// Auto CLI sync runs at most this often...
pub const CLI_SYNC_MIN_SECS: i64 = 300;
/// ...and only when Gemini was used since the last sync, or once this much time has passed.
pub const CLI_SYNC_MAX_SECS: i64 = 900;

/// Shared rule (Python & Rust `should_auto_sync_cli`) for the automatic agy sync.
pub fn should_auto_sync_cli(now_ts: i64, last_sync_ts: i64, gemini_last_activity: Option<i64>) -> bool {
    if last_sync_ts <= 0 {
        return true;
    }
    let age = now_ts - last_sync_ts;
    if age >= CLI_SYNC_MAX_SECS {
        return true;
    }
    age >= CLI_SYNC_MIN_SECS && gemini_last_activity.is_some_and(|t| t > last_sync_ts)
}

pub fn sync_live_cli_quotas() -> LiveQuotaMap {
    let mut out: LiveQuotaMap = HashMap::new();
    let mut cmd = Command::new("agy");
    // --no-server: use an embedded language server. Without it agy relaunches itself to start a
    // shared server, and that child opens a visible console window on Windows.
    cmd.args(["--no-server", "usage", "--json"]);
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    let Some(text) = run_with_timeout(cmd, Duration::from_secs(15)) else {
        return out;
    };
    let Ok(v) = serde_json::from_str::<Value>(&text) else {
        return out;
    };
    let Some(groups) = v
        .get("command")
        .and_then(|c| c.get("data"))
        .and_then(|d| d.get("groups"))
        .and_then(Value::as_array)
    else {
        return out;
    };
    let now_ts = Utc::now().timestamp();
    let mut g5 = None;
    let mut g7 = None;
    for g in groups {
        let Some(buckets) = g.get("buckets").and_then(Value::as_array) else {
            continue;
        };
        for b in buckets {
            let bid = b.get("id").and_then(Value::as_str).unwrap_or("").to_lowercase();
            let Some(rem) = b.get("remaining_fraction").and_then(Value::as_f64) else {
                continue;
            };
            let used_pct = ((1.0 - rem) * 100.0).clamp(0.0, 100.0);
            let resets_at = parse_ts(b.get("reset_time"));
            let rd = LiveQuotaReading {
                rec_ts: now_ts,
                used_pct,
                resets_at,
            };
            if bid == "gemini-5h" {
                g5 = Some(rd);
            } else if bid == "gemini-weekly" {
                g7 = Some(rd);
            }
        }
    }
    if g5.is_some() || g7.is_some() {
        out.insert("gemini".to_string(), (g5, g7));
    }
    out
}

/// Applies the freshest live quota reading (opt-in CLI sync or local Orca cache).
/// A reading only wins when it is newer than the reading the summary is already based on
/// (`existing_ts`, 0 = none). Stale or already-reset readings are projected onto `now`.
#[allow(clippy::too_many_arguments)]
fn apply_live_overrides(
    summary: &mut AgentSummary,
    now_ts: i64,
    orca: &LiveQuotaMap,
    cli: &LiveQuotaMap,
    existing_ts: (i64, i64),
    events: &[(i64, u64)],
    default_caps: (f64, f64),
    recurring_7d: bool,
    snap_hour: bool,
) {
    for is_5h in [true, false] {
        let mut best: Option<&LiveQuotaReading> = None;
        for src in [orca, cli] {
            if let Some((r5, r7)) = src.get(&summary.agent) {
                if let Some(rd) = if is_5h { r5.as_ref() } else { r7.as_ref() } {
                    if best.map_or(true, |b| rd.rec_ts > b.rec_ts) {
                        best = Some(rd);
                    }
                }
            }
        }
        let Some(rd) = best else { continue };
        // Shared rule (Python & Rust): a live reading replaces the base reading only when newer.
        // The base time is 0 when the summary has no server-based value yet.
        let base_ts = if is_5h { existing_ts.0 } else { existing_ts.1 };
        if base_ts > 0 && rd.rec_ts <= base_ts {
            continue;
        }
        let win_secs = if is_5h { 5 * 3600 } else { 7 * 86400 };
        let cap = calibrated_cap(
            &summary.agent,
            if is_5h { "5h" } else { "7d" },
            events,
            win_secs,
            now_ts,
            rd.rec_ts,
            Some(rd.used_pct),
            rd.resets_at,
            if is_5h { default_caps.0 } else { default_caps.1 },
        );
        let Some((used, r_at, live, win_tok)) = project_quota_reading(
            events,
            win_secs,
            now_ts,
            rd.rec_ts,
            Some(rd.used_pct),
            rd.resets_at,
            cap,
            recurring_7d && !is_5h,
            snap_hour,
        ) else {
            continue;
        };
        let avail = Some((100.0 - used).clamp(0.0, 100.0) as f32);
        if is_5h {
            summary.avail_5h_pct = avail;
            summary.limit_5h_is_live = live;
            summary.resets_5h_at = r_at;
            summary.as_of_5h = rd.rec_ts;
            if !events.is_empty() {
                summary.window_5h_tokens = win_tok;
            }
        } else {
            summary.avail_7d_pct = avail;
            summary.limit_7d_is_live = live;
            summary.resets_7d_at = r_at;
            summary.as_of_7d = rd.rec_ts;
            if !events.is_empty() {
                summary.window_7d_tokens = win_tok;
            }
        }
    }
}

pub fn collect_all(
    timeframe: Timeframe,
    caps: &CustomCaps,
    live_cli: &LiveQuotaMap,
) -> Vec<AgentSummary> {
    let Some(home) = dirs::home_dir() else {
        return Vec::new();
    };
    let orca = read_orca_quota_cache(&home);
    collect_all_at(&home, Utc::now().timestamp(), timeframe, caps, live_cli, &orca)
}

/// `collect_all` with an explicit home folder, clock and Orca readings (used by the shared
/// Python / Rust fixture tests).
pub fn collect_all_at(
    home: &Path,
    now: i64,
    timeframe: Timeframe,
    caps: &CustomCaps,
    live_cli: &LiveQuotaMap,
    orca: &LiveQuotaMap,
) -> Vec<AgentSummary> {
    let cutoff = timeframe.cutoff_secs(now);
    let cutoff_5h = now - 5 * 3600;
    let cutoff_7d = now - 7 * 86400;
    let cutoff_hist = now - 375 * 86400;

    // Each provider is isolated: a panic in one collector must not hide the others.
    let guarded = |f: &dyn Fn() -> Option<AgentSummary>| -> Option<AgentSummary> {
        match std::panic::catch_unwind(std::panic::AssertUnwindSafe(f)) {
            Ok(v) => v,
            Err(_) => {
                log_warning("a provider collector panicked; other providers are unaffected");
                None
            }
        }
    };
    let mut out = Vec::new();
    if home.join(".claude").exists() {
        out.extend(guarded(&|| {
            Some(collect_claude(home, now, cutoff, cutoff_5h, cutoff_7d, cutoff_hist, caps, orca, live_cli))
        }));
    }
    if home.join(".codex").exists() {
        out.extend(guarded(&|| {
            Some(collect_openai(home, now, cutoff, cutoff_5h, cutoff_7d, cutoff_hist, orca, live_cli))
        }));
    }
    if home.join(".gemini").exists() {
        out.extend(guarded(&|| {
            Some(collect_google(home, now, cutoff, cutoff_5h, cutoff_7d, cutoff_hist, caps, orca, live_cli))
        }));
    }
    for (agent, name, rgb, rels) in GENERIC_PROVIDERS {
        out.extend(guarded(&|| collect_generic(home, agent, name, rgb, rels, cutoff, cutoff_5h, cutoff_7d, cutoff_hist)));
    }
    out
}

#[cfg(test)]
mod quota_projection_tests {
    use super::{
        calibrate_cap, claude_poll_notice, claude_signin_issue, is_5h_idle, AgentSummary, ClaudePollState, HashMap, PollIssue, parse_claude_usage_response, parse_openai_usage_response, project_quota_reading,
        read_claude_oauth_token, read_codex_oauth_token, should_auto_sync_cli, should_poll_usage,
    };

    const H: i64 = 3600;
    const D: i64 = 86400;

    #[test]
    fn weekly_rolls_forward_with_calibrated_cap_after_server_reset() {
        let now = 1_800_000_000i64;
        let r_old = now - 2 * D;
        let events = vec![(r_old - 3 * D, 600_000_000u64), (now - D, 80_000_000u64)];
        let (cap, measured) = calibrate_cap(&events, 7 * D, r_old - H, Some(60.0), Some(r_old), 700e6, 0.0);
        assert!((cap - 1e9).abs() < 1.0 && (measured - 1e9).abs() < 1.0);
        let (used, r_at, live, tok) = project_quota_reading(
            &events, 7 * D, now, r_old - H, Some(60.0), Some(r_old), cap, true, true,
        )
        .unwrap();
        assert!((used - 8.0).abs() < 1e-6);
        assert_eq!(r_at, Some(r_old + 7 * D));
        assert!(!live);
        assert_eq!(tok, 80_000_000);
    }

    #[test]
    fn stale_reading_uses_calibrated_delta() {
        let now = 1_800_000_000i64;
        let events = vec![(now - D, 100_000_000u64), (now - 600, 50_000_000u64)];
        let (cap, _) = calibrate_cap(&events, 7 * D, now - H, Some(10.0), Some(now + 5 * D), 700e6, 0.0);
        let (used, _, live, _) = project_quota_reading(
            &events, 7 * D, now, now - H, Some(10.0), Some(now + 5 * D), cap, true, true,
        )
        .unwrap();
        assert!((used - 15.0).abs() < 1e-6);
        assert!(!live);
    }

    #[test]
    fn expired_5h_without_new_tokens_is_full_but_an_estimate() {
        let now = 1_800_000_000i64;
        let events = vec![(now - 4 * H, 20_000_000u64)];
        let (used, r_at, live, tok) = project_quota_reading(
            &events, 5 * H, now, now - 3 * H, Some(40.0), Some(now - 600), 110e6, false, true,
        )
        .unwrap();
        assert_eq!(used, 0.0);
        assert_eq!(r_at, None);
        assert!(!live);
        assert_eq!(tok, 0);
    }

    #[test]
    fn reading_without_reset_expires_after_one_window() {
        let now = 1_800_000_000i64;
        assert!(project_quota_reading(&[], 5 * H, now, now - 6 * H, Some(70.0), None, 0.0, false, false).is_none());
    }

    // Same cases as Python TestCalibrationGuards.test_calibrate_cap_rules.
    #[test]
    fn calibrate_cap_rules() {
        let ev = vec![(1000i64, 2_000_000u64)];
        assert_eq!(calibrate_cap(&ev, 5000, 2000, Some(10.0), Some(3000), 0.0, 0.0), (20e6, 20e6));
        assert_eq!(calibrate_cap(&ev, 5000, 2000, Some(10.0), Some(3000), 0.0, 50e6), (50e6, 20e6));
        assert_eq!(calibrate_cap(&ev, 5000, 2000, Some(2.0), Some(3000), 0.0, 50e6), (50e6, 0.0));
        assert_eq!(calibrate_cap(&ev, 5000, 2000, Some(2.0), Some(3000), 0.0, 0.0), (100e6, 0.0));
        assert_eq!(calibrate_cap(&ev, 5000, 2000, Some(0.5), Some(3000), 700e6, 0.0), (700e6, 0.0));
        assert_eq!(calibrate_cap(&ev, 5000, 2000, Some(40.0), Some(3000), 700e6, 0.0), (175e6, 5e6));
    }

    #[test]
    fn off_machine_usage_does_not_collapse_bar() {
        // 40% used on the server but only 1M tokens logged here; 2M local tokens since.
        let now = 1_800_000_000i64;
        let events = vec![(now - 2 * D, 1_000_000u64), (now - 600, 2_000_000u64)];
        let (cap, _) = calibrate_cap(&events, 7 * D, now - H, Some(40.0), Some(now + 3 * D), 700e6, 0.0);
        let (used, _, live, _) = project_quota_reading(
            &events, 7 * D, now, now - H, Some(40.0), Some(now + 3 * D), cap, true, true,
        )
        .unwrap();
        assert!((used - (40.0 + 2.0 / 1.75)).abs() < 1e-6);
        assert!(!live);
    }

    #[test]
    fn projection_rise_is_limited_to_25_points() {
        let now = 1_800_000_000i64;
        let events = vec![(now - H, 1_000_000u64), (now - 60, 500_000_000u64)];
        let (used, _, live, _) =
            project_quota_reading(&events, 7 * D, now, now - 1800, Some(10.0), Some(now + D), 10e6, false, false)
                .unwrap();
        assert!((used - 35.0).abs() < 1e-9);
        assert!(!live);
    }

    #[cfg(unix)]
    #[test]
    fn hung_cli_is_killed_after_timeout() {
        let start = std::time::Instant::now();
        let mut cmd = std::process::Command::new("sleep");
        cmd.arg("5");
        assert!(super::run_with_timeout(cmd, std::time::Duration::from_millis(300)).is_none());
        assert!(start.elapsed() < std::time::Duration::from_secs(3));
        let mut ok = std::process::Command::new("echo");
        ok.arg("hi");
        assert_eq!(super::run_with_timeout(ok, std::time::Duration::from_secs(5)).as_deref(), Some("hi\n"));
    }

    #[test]
    fn old_reading_is_not_live_even_without_local_tokens() {
        let now = 1_800_000_000i64;
        let fresh = project_quota_reading(&[], 5 * H, now, now - 300, Some(2.0), Some(now + H), 0.0, false, false).unwrap();
        assert!(fresh.2, "a 5-minute-old reading is live");
        let old = project_quota_reading(&[], 5 * H, now, now - 5400, Some(2.0), Some(now + H), 0.0, false, false).unwrap();
        assert_eq!(old.0, 2.0);
        assert!(!old.2, "a 90-minute-old reading keeps its value but is not live");
    }

    #[test]
    fn claude_idle_window_label_and_poll_notice() {
        // Same cases as Python TestClaudeIdleWindow.
        let mut s = AgentSummary {
            agent: "claude".into(),
            display_name: String::new(),
            tier: String::new(),
            logo_kind: String::new(),
            accent_rgb: [0; 3],
            total_tokens: 0,
            window_5h_tokens: 0,
            window_7d_tokens: 0,
            avail_5h_pct: Some(100.0),
            avail_7d_pct: None,
            limit_5h_is_live: false,
            limit_7d_is_live: false,
            resets_5h_at: None,
            resets_7d_at: None,
            as_of_5h: 0,
            as_of_7d: 0,
            last_activity: None,
            model_usage: Vec::new(),
            daily_tokens: HashMap::new(),
        };
        assert!(is_5h_idle(&s));
        s.resets_5h_at = Some(1_800_000_000);
        assert!(!is_5h_idle(&s)); // window running: countdown
        s.resets_5h_at = None;
        s.avail_5h_pct = Some(80.0);
        assert!(!is_5h_idle(&s)); // used elsewhere, reset time unknown
        s.avail_5h_pct = None;
        assert!(!is_5h_idle(&s)); // no reading at all
        s.avail_5h_pct = Some(100.0);
        s.agent = "codex".into();
        assert!(!is_5h_idle(&s));

        assert!(claude_poll_notice(PollIssue::None, false).is_none());
        assert!(claude_poll_notice(PollIssue::SignIn, true).is_none());
        assert_eq!(claude_poll_notice(PollIssue::SignIn, false).unwrap().0, "⚠ Sign-in needed");
        assert_eq!(claude_poll_notice(PollIssue::Failed, false).unwrap().0, "⚠ Usage check failed");
        assert_eq!(claude_poll_notice(PollIssue::Expired, false).unwrap().0, "⚠ Usage check paused");
    }

    #[test]
    fn claude_signin_issue_and_retry_after_new_signin() {
        // Same cases as Python TestClaudeIdleWindow.test_signin_*.
        let dir = std::env::temp_dir().join(format!("jatm-signin-{}", std::process::id()));
        std::fs::create_dir_all(dir.join(".claude")).unwrap();
        let cred = dir.join(".claude").join(".credentials.json");
        assert_eq!(claude_signin_issue(&dir), PollIssue::SignIn); // no file
        std::fs::write(&cred, r#"{"claudeAiOauth":{"accessToken":"a","refreshToken":"r","expiresAt":1}}"#).unwrap();
        assert_eq!(claude_signin_issue(&dir), PollIssue::Expired);
        std::fs::write(&cred, r#"{"claudeAiOauth":{"accessToken":"a","expiresAt":1}}"#).unwrap();
        assert_eq!(claude_signin_issue(&dir), PollIssue::SignIn); // cannot be renewed
        let _ = std::fs::remove_dir_all(&dir);

        let t = std::time::SystemTime::UNIX_EPOCH;
        let mut s = ClaudePollState { issue: PollIssue::Failed, attempt_ts: 100, backoff_until: 1000, cred_mtime: Some(t), ..Default::default() };
        s.retry_now_if_signin_changed(Some(t));
        assert_eq!((s.attempt_ts, s.backoff_until), (100, 1000)); // same sign-in: keep waiting
        s.retry_now_if_signin_changed(Some(t + std::time::Duration::from_secs(1)));
        assert_eq!((s.attempt_ts, s.backoff_until), (0, 0));
    }

    #[test]
    fn claude_poll_rule() {
        let now = 1_800_000_000i64;
        // Same table as Python TestClaudeUsagePoll.test_rule_table.
        assert!(should_poll_usage(now, 0, 0, 0, false)); // never polled, no reading
        assert!(!should_poll_usage(now, 0, now - 100, 0, false)); // reading still fresh
        assert!(should_poll_usage(now, 0, now - 540, 0, false)); // reading 9 min old
        assert!(!should_poll_usage(now, now - 200, now - 3600, 0, false)); // polled 200 s ago
        assert!(!should_poll_usage(now, now - 400, now - 3600, now + 10, false)); // backing off
        assert!(should_poll_usage(now, now - 400, now - 3600, now + 10, true)); // manual refresh
        assert!(!should_poll_usage(now, now - 30, now - 3600, 0, true)); // manual, 30 s ago
    }

    #[test]
    fn claude_usage_response_and_token() {
        let now = 1_800_000_000i64;
        let v: serde_json::Value = serde_json::from_str(
            r#"{"five_hour":{"utilization":61.0,"resets_at":"2027-01-15T10:00:00Z"},"seven_day":{"utilization":19.0,"resets_at":null}}"#,
        )
        .unwrap();
        let (h5, d7) = parse_claude_usage_response(&v, now);
        let h5 = h5.unwrap();
        assert_eq!((h5.rec_ts, h5.used_pct, h5.resets_at), (now, 61.0, Some(1_800_007_200)));
        assert_eq!(d7.unwrap().resets_at, None);

        let dir = std::env::temp_dir().join(format!("jatm-oauth-{}", std::process::id()));
        std::fs::create_dir_all(dir.join(".claude")).unwrap();
        let cred = dir.join(".claude").join(".credentials.json");
        std::fs::write(&cred, format!(r#"{{"claudeAiOauth":{{"accessToken":"tok","expiresAt":{}}}}}"#, (now + 3600) * 1000)).unwrap();
        assert_eq!(read_claude_oauth_token(&dir, now).as_deref(), Some("tok"));
        std::fs::write(&cred, format!(r#"{{"claudeAiOauth":{{"accessToken":"tok","expiresAt":{}}}}}"#, (now + 30) * 1000)).unwrap();
        assert_eq!(read_claude_oauth_token(&dir, now), None); // expires within a minute
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn openai_usage_response_and_token() {
        let now = 1_800_000_000i64;
        // Weekly-only plan reported as primary: must land in the weekly bar.
        let v: serde_json::Value = serde_json::from_str(
            r#"{"rate_limit":{"primary_window":{"used_percent":42.0,"limit_window_seconds":604800,"reset_at":1800100000},"secondary_window":null}}"#,
        )
        .unwrap();
        let (h5, d7) = parse_openai_usage_response(&v, now);
        assert!(h5.is_none());
        let d7 = d7.unwrap();
        assert_eq!((d7.used_pct, d7.resets_at), (42.0, Some(1_800_100_000)));
        let v: serde_json::Value = serde_json::from_str(
            r#"{"rate_limit":{"primary_window":{"used_percent":7.5,"limit_window_seconds":18000,"reset_after_seconds":600},"secondary_window":{"used_percent":30,"limit_window_seconds":604800}}}"#,
        )
        .unwrap();
        let (h5, d7) = parse_openai_usage_response(&v, now);
        assert_eq!(h5.unwrap().resets_at, Some(now + 600));
        assert_eq!(d7.unwrap().used_pct, 30.0);

        // JWT payload {"exp": now + 3600} / {"exp": now + 30}, base64url without padding.
        let jwt = |exp: i64| {
            let payload = format!(r#"{{"exp":{}}}"#, exp);
            let b64: String = {
                const T: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
                let bytes = payload.as_bytes();
                let mut out = String::new();
                for chunk in bytes.chunks(3) {
                    let n = chunk.iter().enumerate().fold(0u32, |acc, (i, b)| acc | (*b as u32) << (16 - 8 * i));
                    for i in 0..(chunk.len() + 1) {
                        out.push(T[((n >> (18 - 6 * i)) & 63) as usize] as char);
                    }
                }
                out
            };
            format!("h.{}.s", b64)
        };
        let dir = std::env::temp_dir().join(format!("jatm-codex-{}", std::process::id()));
        std::fs::create_dir_all(dir.join(".codex")).unwrap();
        let auth = dir.join(".codex").join("auth.json");
        std::fs::write(&auth, format!(r#"{{"tokens":{{"access_token":"{}","account_id":"acct"}}}}"#, jwt(now + 3600))).unwrap();
        let (tok, acct) = read_codex_oauth_token(&dir, now).unwrap();
        assert_eq!((tok, acct.as_deref()), (jwt(now + 3600), Some("acct")));
        std::fs::write(&auth, format!(r#"{{"tokens":{{"access_token":"{}"}}}}"#, jwt(now + 30))).unwrap();
        assert!(read_codex_oauth_token(&dir, now).is_none()); // expires within a minute
        std::fs::write(&auth, r#"{"OPENAI_API_KEY":"sk-x","tokens":null}"#).unwrap();
        assert!(read_codex_oauth_token(&dir, now).is_none()); // API-key sign-in
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn auto_cli_sync_rule() {
        let now = 1_800_000_000i64;
        // Same table as Python TestCliSyncRule.
        assert!(should_auto_sync_cli(now, 0, None)); // never synced
        assert!(!should_auto_sync_cli(now, now - 200, Some(now - 10))); // under 5 min
        assert!(should_auto_sync_cli(now, now - 400, Some(now - 10))); // Gemini used since
        assert!(!should_auto_sync_cli(now, now - 400, Some(now - 500))); // idle since
        assert!(!should_auto_sync_cli(now, now - 400, None));
        assert!(should_auto_sync_cli(now, now - 900, None)); // 15 min cap
    }

    #[test]
    fn reading_without_time_is_never_live() {
        let now = 1_800_000_000i64;
        let (used, _, live, _) =
            project_quota_reading(&[], 5 * H, now, 0, Some(30.0), Some(now + H), 0.0, false, false).unwrap();
        assert_eq!(used, 30.0);
        assert!(!live);
    }
}

#[cfg(test)]
mod parity_fixtures {
    //! Runs the shared fixtures in tests/fixtures/parity (same cases as Python
    //! tests/test_parity_fixtures.py). Only fields listed in each case.json are compared.
    use super::*;

    fn summarize(s: &AgentSummary) -> HashMap<&'static str, Value> {
        let f = |v: Option<f32>| v.map(|x| Value::from(x as f64)).unwrap_or(Value::Null);
        let i = |v: Option<i64>| v.map(Value::from).unwrap_or(Value::Null);
        HashMap::from([
            ("total_tokens", Value::from(s.total_tokens)),
            ("window_5h_tokens", Value::from(s.window_5h_tokens)),
            ("window_7d_tokens", Value::from(s.window_7d_tokens)),
            ("avail_5h_pct", f(s.avail_5h_pct)),
            ("avail_7d_pct", f(s.avail_7d_pct)),
            ("live_5h", Value::from(s.limit_5h_is_live)),
            ("live_7d", Value::from(s.limit_7d_is_live)),
            ("resets_5h_at", i(s.resets_5h_at)),
            ("resets_7d_at", i(s.resets_7d_at)),
            ("as_of_5h", Value::from(s.as_of_5h)),
            ("as_of_7d", Value::from(s.as_of_7d)),
        ])
    }

    fn timeframe(name: &str) -> Timeframe {
        match name {
            "5h" => Timeframe::FiveH,
            "today" => Timeframe::Today,
            "7d" => Timeframe::SevenD,
            "30d" => Timeframe::ThirtyD,
            _ => Timeframe::All,
        }
    }

    #[test]
    fn parity_fixtures() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("tests").join("fixtures").join("parity");
        let mut dirs: Vec<PathBuf> = fs::read_dir(&root)
            .expect("tests/fixtures/parity exists")
            .flatten()
            .map(|e| e.path())
            .filter(|p| p.join("case.json").is_file())
            .collect();
        dirs.sort();
        assert!(!dirs.is_empty());
        let mut failures: Vec<String> = Vec::new();
        for dir in dirs {
            let name = dir.file_name().unwrap().to_string_lossy().to_string();
            let case: Value = serde_json::from_str(&fs::read_to_string(dir.join("case.json")).unwrap()).unwrap();
            let home = dir.join("home");
            let now = case["now"].as_i64().unwrap();
            let orca_path = home.join(".config").join("orca").join("orca-usage-readings.json");
            let orca = if orca_path.is_file() { read_orca_file(&orca_path) } else { HashMap::new() };
            TEST_CAP_STORE.with(|c| c.borrow_mut().clear());
            let got: HashMap<String, HashMap<&'static str, Value>> = collect_all_at(
                &home,
                now,
                timeframe(case["timeframe"].as_str().unwrap_or("all")),
                &CustomCaps::default(),
                &HashMap::new(),
                &orca,
            )
            .iter()
            .map(|s| (s.agent.clone(), summarize(s)))
            .collect();
            let expected = case["agents"].as_object().unwrap();
            let mut got_agents: Vec<&String> = got.keys().collect();
            got_agents.sort();
            let mut want_agents: Vec<&String> = expected.keys().collect();
            want_agents.sort();
            if got_agents != want_agents {
                failures.push(format!("{name}: providers {got_agents:?} != {want_agents:?}"));
                continue;
            }
            for (agent, fields) in expected {
                for (field, want) in fields.as_object().unwrap() {
                    let have = got[agent].get(field.as_str()).cloned().unwrap_or(Value::Null);
                    let ok = match (want, &have) {
                        (Value::Null, h) => h.is_null(),
                        (Value::Bool(w), h) => h.as_bool() == Some(*w),
                        (w, h) => match (w.as_f64(), h.as_f64()) {
                            (Some(w), Some(h)) => (w - h).abs() <= if field.starts_with("resets_") { 1.0 } else { 0.01 },
                            _ => false,
                        },
                    };
                    if !ok {
                        failures.push(format!("{name}/{agent}.{field}: got {have}, want {want}"));
                    }
                }
            }
        }
        assert!(failures.is_empty(), "parity fixture mismatches:\n{}", failures.join("\n"));
    }
}
