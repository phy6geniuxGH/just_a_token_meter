use chrono::{DateTime, Local, TimeZone, Utc};
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::Command;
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

struct CachedWindow {
    pct: Option<f64>,
    resets_at: Option<i64>,
}

struct ClaudeCachedUtil {
    fetched_ts: i64,
    five_hour: Option<CachedWindow>,
    seven_day: Option<CachedWindow>,
}

fn read_claude_cached_utilization(home: &Path) -> Option<ClaudeCachedUtil> {
    let p = home.join(".claude.json");
    let text = fs::read_to_string(p).ok()?;
    let v: Value = serde_json::from_str(&text).ok()?;
    let cuu = v.get("cachedUsageUtilization")?;
    let util = cuu.get("utilization")?;
    let fetched_ts = parse_ts(cuu.get("fetchedAtMs")).unwrap_or(0);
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
        five_hour: parse_win("five_hour"),
        seven_day: parse_win("seven_day"),
    })
}

fn collect_claude(
    home: &Path,
    cutoff: Option<i64>,
    _cutoff_5h: i64,
    _cutoff_7d: i64,
    cutoff_hist: i64,
    caps: &CustomCaps,
) -> AgentSummary {
    let mut total_tokens = 0u64;
    let mut last_act: Option<i64> = None;
    let mut models: HashMap<String, u64> = HashMap::new();
    let mut daily: HashMap<String, u64> = HashMap::new();
    let mut all_events: Vec<(i64, u64)> = Vec::new();

    let now_ts = Utc::now().timestamp();
    let cached_util = read_claude_cached_utilization(home);
    let fetched_ts = cached_util.as_ref().map(|c| c.fetched_ts).unwrap_or(0);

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

    if let Some(cu) = cached_util {
        if let Some(w) = cu.five_hour {
            if let Some(r5) = w.resets_at {
                if r5 > now_ts {
                    resets_5h_at = Some(r5);
                    let win5_start = r5 - 5 * 3600;
                    w5 = all_events
                        .iter()
                        .filter(|(ts, _)| *ts >= win5_start)
                        .map(|(_, t)| *t)
                        .sum();
                    let delta_5h: u64 = all_events
                        .iter()
                        .filter(|(ts, _)| *ts >= win5_start && fetched_ts > 0 && *ts > fetched_ts)
                        .map(|(_, t)| *t)
                        .sum();
                    if let Some(pct5) = w.pct {
                        if delta_5h == 0 || (fetched_ts > 0 && now_ts - fetched_ts < 120) {
                            avail_5h_pct = Some((100.0 - pct5.clamp(0.0, 100.0)) as f32);
                            limit_5h_is_live = true;
                        } else if caps.claude_5h_m > 0.0 {
                            let used = (pct5 + (delta_5h as f64 / (caps.claude_5h_m * 1_000_000.0)) * 100.0)
                                .clamp(0.0, 100.0);
                            avail_5h_pct = Some((100.0 - used) as f32);
                            limit_5h_is_live = false;
                        }
                    } else {
                        avail_5h_pct = pct_from_cap(w5, caps.claude_5h_m);
                    }
                }
            }
        }
        if let Some(w) = cu.seven_day {
            if let Some(r7) = w.resets_at {
                if r7 > now_ts {
                    resets_7d_at = Some(r7);
                    let win7_start = r7 - 7 * 86400;
                    w7 = all_events
                        .iter()
                        .filter(|(ts, _)| *ts >= win7_start)
                        .map(|(_, t)| *t)
                        .sum();
                    let delta_7d: u64 = all_events
                        .iter()
                        .filter(|(ts, _)| *ts >= win7_start && fetched_ts > 0 && *ts > fetched_ts)
                        .map(|(_, t)| *t)
                        .sum();
                    if let Some(pct7) = w.pct {
                        if delta_7d == 0 || (fetched_ts > 0 && now_ts - fetched_ts < 120) {
                            avail_7d_pct = Some((100.0 - pct7.clamp(0.0, 100.0)) as f32);
                            limit_7d_is_live = true;
                        } else if caps.claude_7d_m > 0.0 {
                            let used = (pct7 + (delta_7d as f64 / (caps.claude_7d_m * 1_000_000.0)) * 100.0)
                                .clamp(0.0, 100.0);
                            avail_7d_pct = Some((100.0 - used) as f32);
                            limit_7d_is_live = false;
                        }
                    } else {
                        avail_7d_pct = pct_from_cap(w7, caps.claude_7d_m);
                    }
                }
            }
        }
    }

    AgentSummary {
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
    }
}

fn collect_openai(
    home: &Path,
    cutoff: Option<i64>,
    cutoff_5h: i64,
    cutoff_7d: i64,
    cutoff_hist: i64,
    orca: &LiveQuotaMap,
) -> (AgentSummary, i64) {
    let mut total_tokens = 0u64;
    let mut w5 = 0u64;
    let mut w7 = 0u64;
    let mut all_5h_events: Vec<(i64, u64)> = Vec::new();
    let mut all_7d_events: Vec<(i64, u64)> = Vec::new();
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
            let mut file_rl: Option<Value> = None;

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
                        file_rl = Some(rl.clone());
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
                if ts >= cutoff_5h {
                    w5 += delta;
                    all_5h_events.push((ts, delta));
                }
                if ts >= cutoff_7d {
                    w7 += delta;
                    all_7d_events.push((ts, delta));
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
            if let Some(rl) = file_rl {
                if latest_rl.as_ref().map_or(true, |(t, _)| mtime > *t) {
                    latest_rl = Some((mtime, rl));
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
    let rl_ts = latest_rl.as_ref().map(|(m, _)| *m).unwrap_or(0);
    let mut avail_5h = None;
    let mut avail_7d = None;
    let mut resets_5h = None;
    let mut resets_7d = None;
    let mut expired_r5: Option<i64> = None;
    let mut expired_r7: Option<i64> = None;
    if let Some((_, rl)) = latest_rl {
        if let Some(p) = rl.get("primary") {
            let r5 = parse_ts(p.get("resets_at"));
            if r5.map_or(true, |t| t > now_ts) {
                if let Some(u) = p.get("used_percent").and_then(Value::as_f64) {
                    avail_5h = Some((100.0 - u).clamp(0.0, 100.0) as f32);
                }
                resets_5h = r5;
            } else {
                expired_r5 = r5;
            }
        }
        if let Some(s) = rl.get("secondary") {
            let r7 = parse_ts(s.get("resets_at"));
            if r7.map_or(true, |t| t > now_ts) {
                if let Some(u) = s.get("used_percent").and_then(Value::as_f64) {
                    avail_7d = Some((100.0 - u).clamp(0.0, 100.0) as f32);
                }
                resets_7d = r7;
            } else {
                expired_r7 = r7;
            }
        }
    }

    if let Some((o5, o7)) = orca.get("codex") {
        if let Some(r5) = o5.as_ref().and_then(|x| x.resets_at) {
            if r5 <= now_ts && expired_r5.map_or(true, |e| r5 > e) {
                expired_r5 = Some(r5);
            }
        }
        if let Some(r7) = o7.as_ref().and_then(|x| x.resets_at) {
            if r7 <= now_ts && expired_r7.map_or(true, |e| r7 > e) {
                expired_r7 = Some(r7);
            }
        }
    }

    if avail_5h.is_none() {
        if let Some(er5) = expired_r5 {
            w5 = all_5h_events
                .iter()
                .filter(|(ts, _)| *ts >= er5)
                .map(|(_, t)| *t)
                .sum();
        }
    }
    if avail_7d.is_none() {
        if let Some(er7) = expired_r7 {
            w7 = all_7d_events
                .iter()
                .filter(|(ts, _)| *ts >= er7)
                .map(|(_, t)| *t)
                .sum();
        }
    }

    let summary = AgentSummary {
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
        limit_5h_is_live: avail_5h.is_some(),
        limit_7d_is_live: avail_7d.is_some(),
        resets_5h_at: resets_5h,
        resets_7d_at: resets_7d,
        last_activity: last_act,
        model_usage: finalize_models("codex", &models),
        daily_tokens: daily,
    };
    (summary, rl_ts)
}

fn collect_google(
    home: &Path,
    cutoff: Option<i64>,
    _cutoff_5h: i64,
    _cutoff_7d: i64,
    cutoff_hist: i64,
    caps: &CustomCaps,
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

    AgentSummary {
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
    }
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

fn apply_live_overrides(
    summary: &mut AgentSummary,
    now_ts: i64,
    orca: &LiveQuotaMap,
    cli: &LiveQuotaMap,
    existing_ts: i64,
) {
    let pick = |is_5h: bool| -> Option<&LiveQuotaReading> {
        let mut best: Option<&LiveQuotaReading> = None;
        for src in [orca, cli] {
            if let Some((r5, r7)) = src.get(&summary.agent) {
                let item = if is_5h { r5.as_ref() } else { r7.as_ref() };
                if let Some(rd) = item {
                    if rd.resets_at.map_or(false, |r| r <= now_ts) {
                        continue;
                    }
                    if rd.rec_ts > 0 && (now_ts - rd.rec_ts) > 6 * 3600 {
                        continue;
                    }
                    if best.map_or(true, |b| rd.rec_ts > b.rec_ts) {
                        best = Some(rd);
                    }
                }
            }
        }
        best
    };

    if let Some(rd) = pick(true) {
        if !summary.limit_5h_is_live || rd.rec_ts > existing_ts {
            summary.avail_5h_pct = Some((100.0 - rd.used_pct).clamp(0.0, 100.0) as f32);
            summary.limit_5h_is_live = true;
            if rd.resets_at.is_some() {
                summary.resets_5h_at = rd.resets_at;
            }
        }
    }
    if let Some(rd) = pick(false) {
        if !summary.limit_7d_is_live || rd.rec_ts > existing_ts {
            summary.avail_7d_pct = Some((100.0 - rd.used_pct).clamp(0.0, 100.0) as f32);
            summary.limit_7d_is_live = true;
            if rd.resets_at.is_some() {
                summary.resets_7d_at = rd.resets_at;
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
        let mut s = collect_claude(&home, cutoff, cutoff_5h, cutoff_7d, cutoff_hist, caps);
        apply_live_overrides(&mut s, now, &orca, live_cli, 0);
        out.push(s);
    }
    if home.join(".codex").exists() {
        let (mut s, rl_ts) = collect_openai(&home, cutoff, cutoff_5h, cutoff_7d, cutoff_hist, &orca);
        apply_live_overrides(&mut s, now, &orca, live_cli, rl_ts);
        if s.avail_5h_pct.is_none() && s.window_5h_tokens == 0 {
            s.avail_5h_pct = Some(100.0);
            s.limit_5h_is_live = true;
            s.resets_5h_at = None;
        }
        if s.avail_7d_pct.is_none() && s.window_7d_tokens == 0 {
            s.avail_7d_pct = Some(100.0);
            s.limit_7d_is_live = true;
            s.resets_7d_at = None;
        }
        out.push(s);
    }
    if home.join(".gemini").exists() {
        let mut s = collect_google(&home, cutoff, cutoff_5h, cutoff_7d, cutoff_hist, caps);
        apply_live_overrides(&mut s, now, &orca, live_cli, 0);
        out.push(s);
    }
    out
}
