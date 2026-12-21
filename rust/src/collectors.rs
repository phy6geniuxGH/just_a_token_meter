use chrono::{DateTime, Local, TimeZone, Utc};
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;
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
                let local_now = Local::now();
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
    DateTime::parse_from_rfc3339(s).ok().map(|dt| dt.timestamp())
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
            return Some((used_pct, None, true, win_tok));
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
            return Some((used_pct, Some(resets_at), exact_time, win_tok));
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
static CAP_STORE: Mutex<Option<HashMap<String, (f64, i64)>>> = Mutex::new(None);

fn cap_store_path() -> Option<PathBuf> {
    if cfg!(test) {
        return None;
    }
    dirs::config_dir().map(|d| d.join("token_meter").join("quota_state.json"))
}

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
    let mut guard = CAP_STORE.lock().unwrap_or_else(|e| e.into_inner());
    let store = guard.get_or_insert_with(load_cap_store);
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

#[allow(clippy::too_many_arguments)]
fn collect_claude(
    home: &Path,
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

    let now_ts = Utc::now().timestamp();
    let cached_util = read_claude_cached_utilization(home);
    let fetched_ts = cached_util.as_ref().map(|c| c.fetched_ts).unwrap_or(0);
    let fetched_exact = cached_util.as_ref().map(|c| c.fetched_exact).unwrap_or(false);

    let root = home.join(".claude").join("projects");
    if root.exists() {
        for entry in WalkDir::new(&root).into_iter().flatten() {
            let path = entry.path();
            if path.extension().and_then(|e| e.to_str()) != Some("jsonl") {
                continue;
            }
            let Ok(file) = fs::File::open(path) else {
                continue;
            };
            let mtime = file_mtime(path);
            let mut by_msg: HashMap<String, (i64, u64, String)> = HashMap::new();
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
                let Some(usage) = msg.get("usage") else {
                    continue;
                };
                let inp = usage.get("input_tokens").and_then(Value::as_u64).unwrap_or(0);
                let cc = usage
                    .get("cache_creation_input_tokens")
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                let cr = usage
                    .get("cache_read_input_tokens")
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                let out = usage.get("output_tokens").and_then(Value::as_u64).unwrap_or(0);
                let tot = inp + cc + cr + out;
                if tot == 0 {
                    continue;
                }
                let ts = parse_ts(v.get("timestamp")).unwrap_or(mtime);
                let model = msg
                    .get("model")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let key = msg
                    .get("id")
                    .and_then(Value::as_str)
                    .or_else(|| v.get("requestId").and_then(Value::as_str))
                    .map(str::to_string)
                    .unwrap_or_else(|| format!("{}:{}", idx, ts));
                let replace = by_msg.get(&key).map(|e| tot >= e.1).unwrap_or(true);
                if replace {
                    by_msg.insert(key, (ts, tot, model));
                }
            }
            for (ts, tot, model) in by_msg.into_values() {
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
        }
    }

    let (mut w5, mut resets_5h_at) = compute_fixed_window(&all_events, 5 * 3600, now_ts, true);
    let (mut w7, mut resets_7d_at) = compute_fixed_window(&all_events, 7 * 86400, now_ts, true);
    let mut avail_5h_pct = pct_from_cap(w5, caps.claude_5h_m);
    let mut avail_7d_pct = pct_from_cap(w7, caps.claude_7d_m);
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
        last_activity: last_act,
        model_usage: finalize_models("claude", &models),
        daily_tokens: daily,
    };
    let caps_live = (caps.claude_5h_m * 1_000_000.0, caps.claude_7d_m * 1_000_000.0);
    apply_live_overrides(
        &mut summary, now_ts, orca, live_cli, (base_5h_ts, base_7d_ts), &all_events, caps_live, true, true,
    );
    summary
}

fn collect_openai(
    home: &Path,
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
            let Ok(file) = fs::File::open(path) else {
                continue;
            };
            let mtime = file_mtime(path);
            let mut prev_total = 0u64;
            let mut cur_model = String::new();
            let mut file_rl: Option<(i64, Value)> = None;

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
                let Some(payload) = v.get("payload") else {
                    continue;
                };
                if (top_type == "turn_context" || top_type == "token_usage_record")
                    && payload.get("model").is_some()
                {
                    if let Some(m) = payload.get("model").and_then(Value::as_str) {
                        cur_model = m.to_string();
                    }
                    if top_type == "turn_context" {
                        continue;
                    }
                }
                if payload.get("type").and_then(Value::as_str) != Some("token_count") {
                    continue;
                }
                if let Some(rl) = payload.get("rate_limits") {
                    if rl.get("primary").is_some() || rl.get("secondary").is_some() {
                        // Remember when the reading was taken (resets_in_seconds + projection).
                        let exact = parse_ts(v.get("timestamp"));
                        let rl_ts = exact.unwrap_or(mtime);
                        let mut rl = rl.clone();
                        if let Some(obj) = rl.as_object_mut() {
                            obj.insert("_exact".into(), Value::Bool(exact.is_some()));
                        }
                        file_rl = Some((rl_ts, rl));
                    }
                }
                let Some(tot_obj) = payload.get("info").and_then(|i| i.get("total_token_usage")) else {
                    continue;
                };
                let cur_tot = tot_obj
                    .get("total_tokens")
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                if cur_tot <= prev_total {
                    continue;
                }
                let delta = cur_tot - prev_total;
                prev_total = cur_tot;
                let ts = parse_ts(v.get("timestamp")).unwrap_or(mtime);
                all_events.push((ts, delta));
                if ts >= cutoff_5h {
                    w5 += delta;
                }
                if ts >= cutoff_7d {
                    w7 += delta;
                }
                if ts >= cutoff_hist {
                    *daily.entry(day_key(ts)).or_insert(0) += delta;
                }
                last_act = Some(last_act.map_or(ts, |l| l.max(ts)));
                if cutoff.map_or(true, |c| ts >= c) {
                    total_tokens += delta;
                    let fam = normalize_model("codex", &cur_model);
                    *models.entry(fam.to_string()).or_insert(0) += delta;
                }
            }
            if let Some((rl_ts, rl)) = file_rl {
                if latest_rl.as_ref().map_or(true, |(t, _)| rl_ts > *t) {
                    latest_rl = Some((rl_ts, rl));
                }
            }
        }
    }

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
                if let Ok(mut stmt) = con.prepare(
                    "SELECT id, updated_at, tokens_used, model FROM threads WHERE tokens_used > 0",
                ) {
                    if let Ok(rows) = stmt.query_map([], |row| {
                        Ok((
                            row.get::<_, String>(0).unwrap_or_default(),
                            row.get::<_, i64>(1).unwrap_or(0),
                            row.get::<_, i64>(2).unwrap_or(0) as u64,
                            row.get::<_, Option<String>>(3).unwrap_or(None).unwrap_or_default(),
                        ))
                    }) {
                        for row in rows.flatten() {
                            let (id, ts, tok, model) = row;
                            if seen_ids.contains(&id.to_lowercase()) || tok == 0 {
                                continue;
                            }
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
                                let fam = normalize_model("codex", &model);
                                *models.entry(fam.to_string()).or_insert(0) += tok;
                            }
                        }
                    }
                }
            }
        }
    }

    let now_ts = Utc::now().timestamp();
    let rl_ts = latest_rl.as_ref().map(|(t, _)| *t).unwrap_or(0);
    let mut avail_5h = None;
    let mut avail_7d = None;
    let mut live_5h = false;
    let mut live_7d = false;
    let mut resets_5h = None;
    let mut resets_7d = None;
    let mut base_5h_ts = 0i64;
    let mut base_7d_ts = 0i64;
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
        last_activity: last_act,
        model_usage: finalize_models("codex", &models),
        daily_tokens: daily,
    };
    apply_live_overrides(
        &mut summary, now_ts, orca, live_cli, (base_5h_ts, base_7d_ts), &all_events, (0.0, 0.0), false, false,
    );
    if summary.avail_5h_pct.is_none() && summary.window_5h_tokens == 0 {
        summary.avail_5h_pct = Some(100.0);
        summary.limit_5h_is_live = true;
        summary.resets_5h_at = None;
    }
    if summary.avail_7d_pct.is_none() && summary.window_7d_tokens == 0 {
        summary.avail_7d_pct = Some(100.0);
        summary.limit_7d_is_live = true;
        summary.resets_7d_at = None;
    }
    summary
}

#[allow(clippy::too_many_arguments)]
fn collect_google(
    home: &Path,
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
    let now_ts = Utc::now().timestamp();

    let gemini_root = home.join(".gemini");
    for sub in ["antigravity-cli", "antigravity"] {
        let brain = gemini_root.join(sub).join("brain");
        if !brain.exists() {
            continue;
        }
        for entry in WalkDir::new(&brain).into_iter().flatten() {
            let path = entry.path();
            if path.file_name().and_then(|n| n.to_str()) != Some("transcript.jsonl") {
                continue;
            }
            let Ok(file) = fs::File::open(path) else {
                continue;
            };
            let mtime = file_mtime(path);
            let mut by_step: HashMap<String, (i64, u64, String)> = HashMap::new();
            for (idx, line) in BufReader::new(file).lines().flatten().enumerate() {
                if !line.contains("\"input_tokens\"") && !line.contains("\"output_tokens\"") {
                    continue;
                }
                let Ok(v) = serde_json::from_str::<Value>(&line) else {
                    continue;
                };
                let inp = v.get("input_tokens").and_then(Value::as_u64).unwrap_or(0);
                let cr = v.get("cache_read_tokens").and_then(Value::as_u64).unwrap_or(0);
                let out = v.get("output_tokens").and_then(Value::as_u64).unwrap_or(0);
                let tot = inp + cr + out;
                if tot == 0 {
                    continue;
                }
                let ts = parse_ts(v.get("created_at")).unwrap_or(mtime);
                let model = v
                    .get("model")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let key = v
                    .get("step_index")
                    .and_then(Value::as_i64)
                    .map(|s| s.to_string())
                    .unwrap_or_else(|| idx.to_string());
                let replace = by_step.get(&key).map(|e| tot >= e.1).unwrap_or(true);
                if replace {
                    by_step.insert(key, (ts, tot, model));
                }
            }
            for (ts, tot, model) in by_step.into_values() {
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
        avail_5h_pct: pct_from_cap(w5, caps.google_5h_m),
        avail_7d_pct: pct_from_cap(w7, caps.google_7d_m),
        limit_5h_is_live: false,
        limit_7d_is_live: false,
        resets_5h_at,
        resets_7d_at,
        last_activity: last_act,
        model_usage: finalize_models("gemini", &models),
        daily_tokens: daily,
    };
    let caps_live = (caps.google_5h_m * 1_000_000.0, caps.google_7d_m * 1_000_000.0);
    apply_live_overrides(&mut summary, now_ts, orca, live_cli, (0, 0), &all_events, caps_live, false, false);
    summary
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
    let mut out: LiveQuotaMap = HashMap::new();
    let Some(path) = find_orca_readings_path(home) else {
        return out;
    };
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
        let used_pct = last
            .get(1)
            .and_then(Value::as_f64)
            .unwrap_or(0.0)
            .clamp(0.0, 100.0);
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

pub fn sync_live_cli_quotas() -> LiveQuotaMap {
    let mut out: LiveQuotaMap = HashMap::new();
    let mut cmd = Command::new("agy");
    cmd.args(["usage", "--json"]);
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    if let Ok(output) = cmd.output() {
        if output.status.success() {
            if let Ok(text) = String::from_utf8(output.stdout) {
                if let Ok(v) = serde_json::from_str::<Value>(&text) {
                    if let Some(groups) = v
                        .get("command")
                        .and_then(|c| c.get("data"))
                        .and_then(|d| d.get("groups"))
                        .and_then(Value::as_array)
                    {
                        let now_ts = Utc::now().timestamp();
                        let mut g5 = None;
                        let mut g7 = None;
                        for g in groups {
                            if let Some(buckets) = g.get("buckets").and_then(Value::as_array) {
                                for b in buckets {
                                    let bid = b
                                        .get("id")
                                        .and_then(Value::as_str)
                                        .unwrap_or("")
                                        .to_lowercase();
                                    let Some(rem) =
                                        b.get("remaining_fraction").and_then(Value::as_f64)
                                    else {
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
                        }
                        if g5.is_some() || g7.is_some() {
                            out.insert("gemini".to_string(), (g5, g7));
                        }
                    }
                }
            }
        }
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
            if !events.is_empty() {
                summary.window_5h_tokens = win_tok;
            }
        } else {
            summary.avail_7d_pct = avail;
            summary.limit_7d_is_live = live;
            summary.resets_7d_at = r_at;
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
    let now = Utc::now().timestamp();
    let cutoff = timeframe.cutoff_secs(now);
    let cutoff_5h = now - 5 * 3600;
    let cutoff_7d = now - 7 * 86400;
    let cutoff_hist = now - 375 * 86400;
    let orca = read_orca_quota_cache(&home);

    let mut out = Vec::new();
    if home.join(".claude").exists() {
        out.push(collect_claude(&home, cutoff, cutoff_5h, cutoff_7d, cutoff_hist, caps, &orca, live_cli));
    }
    if home.join(".codex").exists() {
        out.push(collect_openai(&home, cutoff, cutoff_5h, cutoff_7d, cutoff_hist, &orca, live_cli));
    }
    if home.join(".gemini").exists() {
        out.push(collect_google(&home, cutoff, cutoff_5h, cutoff_7d, cutoff_hist, caps, &orca, live_cli));
    }
    out
}

#[cfg(test)]
mod quota_projection_tests {
    use super::{calibrate_cap, project_quota_reading};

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

    #[test]
    fn reading_without_time_is_never_live() {
        let now = 1_800_000_000i64;
        let (used, _, live, _) =
            project_quota_reading(&[], 5 * H, now, 0, Some(30.0), Some(now + H), 0.0, false, false).unwrap();
        assert_eq!(used, 30.0);
        assert!(!live);
    }
}
