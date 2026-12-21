#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod collectors;

use chrono::{Datelike, Duration as ChronoDuration, Local};
use collectors::{
    collect_all, format_relative_time, format_reset_time_and_eta, format_tokens,
    should_auto_sync_cli, sync_live_cli_quotas, AgentSummary, CustomCaps, LiveQuotaMap, Timeframe,
};
use eframe::egui::{self, Color32, CornerRadius, Pos2, Rect, RichText, Stroke, Vec2};
use std::collections::{HashMap, HashSet};
use std::process::Command;
use std::sync::mpsc::{self, Receiver};
use std::thread;
use std::time::{Duration, Instant};

const APP_VERSION: &str = "0.1.15.0";
const RELEASES_API_URL: &str =
    "https://api.github.com/repos/phy6geniuxGH/just_a_token_meter/releases/latest";
const RELEASES_PAGE_URL: &str =
    "https://github.com/phy6geniuxGH/just_a_token_meter/releases/latest";
const ISSUES_CHOOSE_URL: &str =
    "https://github.com/phy6geniuxGH/just_a_token_meter/issues/new/choose";

// Rounded panel geometry (mirrors panels.py)
const PANEL_RADIUS: u8 = 8; // provider cards, Daily Usage, Activity
const PANEL_BORDER_W: f32 = 2.0;
const SUB_PANEL_RADIUS: u8 = 6; // Limits sub-cards inside a provider card
const SUB_PANEL_BORDER_W: f32 = 1.0;

// Header refresh button (shared rule, mirrors status_logic.py)
const REFRESH_SPINNER_FRAMES: [&str; 4] = ["◐", "◓", "◑", "◒"];
const REFRESH_MIN_SPIN: Duration = Duration::from_millis(600);
const REFRESH_TIMEOUT: Duration = Duration::from_secs(30);
const REFRESH_IDLE_TOOLTIP: &str = "Refresh now: re-read local logs + sync live CLI quota";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum ManualRefreshStage {
    Idle,
    Sync,
    Fetch,
    Done,
}

fn sync_display_name(agent: &str) -> String {
    match agent {
        "claude" => "Claude".to_string(),
        "codex" | "openai" => "OpenAI".to_string(),
        "gemini" => "Google AI".to_string(),
        other => other.to_string(),
    }
}

/// Returns (status_text, tooltip) after a header refresh click.
fn format_manual_refresh_result(
    synced_agents: &[String],
    error: Option<&str>,
    when_hms: &str,
) -> (String, String) {
    if let Some(err) = error {
        let short: String = err.chars().take(60).collect();
        return (
            "Refresh failed".to_string(),
            format!("Refresh failed at {}: {}\nClick to retry", when_hms, short),
        );
    }
    let mut names: Vec<String> = synced_agents
        .iter()
        .filter(|a| !a.is_empty())
        .map(|a| sync_display_name(a))
        .collect();
    names.sort();
    names.dedup();
    let sync_part = if names.is_empty() {
        "no live CLI quota (agy not found or no data)".to_string()
    } else {
        format!("live quota synced: {}", names.join(", "))
    };
    (
        format!("Updated {}", when_hms),
        format!(
            "Updated {} · local logs re-read · {}\nClick to refresh again",
            when_hms, sync_part
        ),
    )
}

fn parse_version_tuple(tag: &str) -> Vec<u32> {
    tag.trim()
        .trim_start_matches(['v', 'V'])
        .split('.')
        .filter_map(|p| {
            let d: String = p.chars().filter(|c| c.is_ascii_digit()).collect();
            d.parse::<u32>().ok()
        })
        .collect()
}

fn join_names(names: &[&str]) -> String {
    match names.len() {
        0 => String::new(),
        1 => names[0].to_string(),
        2 => format!("{} and {}", names[0], names[1]),
        _ => format!("{}, and {}", names[..names.len() - 1].join(", "), names[names.len() - 1]),
    }
}

fn quota_status_message(provider_avails: &[(String, f32)], recently_refreshed: &[String]) -> (String, u8) {
    let ref_strs: Vec<&str> = recently_refreshed
        .iter()
        .map(|s| s.as_str())
        .filter(|s| !s.is_empty())
        .collect();
    if provider_avails.is_empty() {
        if !ref_strs.is_empty() {
            return (format!("{} has just refreshed — ready to use!", join_names(&ref_strs)), 5);
        }
        return ("Let's build".into(), 0);
    }
    let low_names: Vec<&str> = provider_avails
        .iter()
        .filter(|(_, pct)| *pct < 20.0)
        .map(|(n, _)| n.as_str())
        .collect();
    if !low_names.is_empty() {
        let who = if provider_avails.len() >= 2 && low_names.len() == provider_avails.len() {
            "All".to_string()
        } else {
            join_names(&low_names)
        };
        let alt_ref: Vec<&str> = ref_strs
            .iter()
            .copied()
            .filter(|n| !low_names.contains(n))
            .collect();
        if !alt_ref.is_empty() {
            return (
                format!("{} near depletion — {} just refreshed, switch over!", who, join_names(&alt_ref)),
                4,
            );
        }
        return (format!("{} tokens near depletion. Wrap things up!", who), 4);
    }
    if !ref_strs.is_empty() {
        if provider_avails.len() >= 2 && ref_strs.len() >= provider_avails.len() {
            return ("All quotas just refreshed to 100% — let's build!".into(), 5);
        }
        if ref_strs.len() == 1 {
            return (format!("{} has just refreshed to 100% — ready to use!", ref_strs[0]), 5);
        }
        return (format!("{} just refreshed to 100% — ready to use!", join_names(&ref_strs)), 5);
    }
    let min_v = provider_avails
        .iter()
        .map(|(_, p)| *p)
        .fold(f32::INFINITY, f32::min);
    if min_v > 90.0 {
        ("Let's build".into(), 0)
    } else if min_v > 75.0 {
        ("build more".into(), 1)
    } else if min_v > 50.0 {
        ("We still got millage!".into(), 2)
    } else {
        ("We can still get through this".into(), 3)
    }
}

fn is_recently_refreshed_5h(
    avail_5h_pct: Option<f32>,
    resets_5h_at: Option<i64>,
    now_ts: i64,
    prev_avail: Option<f32>,
    prev_reset: Option<i64>,
    last_refreshed_at: Option<i64>,
) -> (bool, Option<i64>) {
    let Some(raw) = avail_5h_pct else {
        return (false, None);
    };
    let avail = raw.clamp(0.0, 100.0);
    if avail < 95.0 {
        return (false, None);
    }
    let mut ref_ts = last_refreshed_at;
    if avail >= 99.5 {
        let jumped_up = prev_avail.map_or(false, |p| p < 95.0);
        let window_rolled = match (prev_reset, resets_5h_at) {
            (Some(pr), Some(nr)) => (nr - pr) > 60,
            _ => false,
        };
        let just_started = resets_5h_at.map_or(false, |r| {
            let rem = r - now_ts;
            (16800..=18300).contains(&rem)
        });
        if jumped_up || window_rolled || (just_started && ref_ts.is_none()) {
            ref_ts = Some(now_ts);
        }
    }
    if let Some(ts) = ref_ts {
        if now_ts - ts <= 900 {
            return (true, Some(ts));
        }
    }
    if avail >= 99.5 {
        if let Some(r) = resets_5h_at {
            let rem = r - now_ts;
            if (16800..=18300).contains(&rem) {
                return (true, Some(ref_ts.unwrap_or(now_ts)));
            }
        }
    }
    (false, None)
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum EyeMood {
    Normal,
    Refreshed,
    Alert,
    Sleepy,
}

fn format_eta_mins(mins: f32) -> String {
    let m = mins.round().max(1.0) as u32;
    if m >= 60 {
        format!("~{}h{:02}m", m / 60, m % 60)
    } else {
        format!("~{}m", m)
    }
}

fn compute_burn_eta_minutes(samples: &[(i64, f32)], now_ts: i64) -> Option<f32> {
    let recent: Vec<(i64, f32)> = samples
        .iter()
        .copied()
        .filter(|(t, _)| now_ts - *t <= 1800)
        .collect();
    if recent.len() < 2 {
        return None;
    }
    let (t0, p0) = recent[0];
    let (t1, p1) = recent[recent.len() - 1];
    let dt_min = (t1 - t0) as f32 / 60.0;
    if dt_min < 1.0 {
        return None;
    }
    let drop = p0 - p1;
    if drop <= 0.25 || p1 <= 0.0 {
        return None;
    }
    let rate = drop / dt_min;
    if rate <= 0.02 {
        return None;
    }
    let eta = p1 / rate;
    if eta > 600.0 {
        return None;
    }
    Some(eta.max(1.0))
}

fn select_best_provider(summaries: &[AgentSummary], hidden: &HashSet<String>) -> Option<String> {
    let candidates: Vec<&AgentSummary> = summaries
        .iter()
        .filter(|s| !hidden.contains(&s.agent))
        .filter(|s| s.avail_5h_pct.map_or(false, |p| p > 0.0))
        .collect();
    if candidates.len() < 2 {
        return None;
    }
    candidates
        .into_iter()
        .max_by(|a, b| {
            let a5 = (a.avail_5h_pct.unwrap_or(0.0) * 10.0).round() as i32;
            let b5 = (b.avail_5h_pct.unwrap_or(0.0) * 10.0).round() as i32;
            let a7 = (a.avail_7d_pct.unwrap_or(-1.0) * 10.0).round() as i32;
            let b7 = (b.avail_7d_pct.unwrap_or(-1.0) * 10.0).round() as i32;
            a5.cmp(&b5)
                .then_with(|| a7.cmp(&b7))
                .then_with(|| b.window_5h_tokens.cmp(&a.window_5h_tokens))
        })
        .map(|s| s.agent.clone())
}

fn compute_weekly_pace_guardrail(s: &AgentSummary, today_key: &str, custom_7d_m: f64) -> Option<f32> {
    let today_tok = *s.daily_tokens.get(today_key).unwrap_or(&0) as f64;
    if today_tok <= 0.0 {
        return None;
    }
    let cap_7d = if let Some(a7) = s.avail_7d_pct {
        if a7 < 98.0 && s.window_7d_tokens > 0 {
            let used_frac = ((100.0 - a7) / 100.0).max(0.02) as f64;
            Some(s.window_7d_tokens as f64 / used_frac)
        } else if custom_7d_m > 0.0 {
            Some(custom_7d_m * 1_000_000.0)
        } else {
            None
        }
    } else if custom_7d_m > 0.0 {
        Some(custom_7d_m * 1_000_000.0)
    } else {
        None
    }?;
    if cap_7d <= 0.0 {
        return None;
    }
    let pct = ((today_tok / cap_7d) * 100.0) as f32;
    if pct > 20.0 { Some(pct) } else { None }
}

fn compute_mascot_eye_mood(
    summaries: &[AgentSummary],
    hidden: &HashSet<String>,
    refreshed: &HashSet<String>,
    now_ts: i64,
    fast_burn: bool,
) -> EyeMood {
    let vis: Vec<&AgentSummary> = summaries
        .iter()
        .filter(|s| !hidden.contains(&s.agent))
        .collect();
    if fast_burn || vis.iter().any(|s| s.avail_5h_pct.map_or(false, |p| p < 20.0)) {
        return EyeMood::Alert;
    }
    if vis.iter().any(|s| refreshed.contains(&s.agent)) {
        return EyeMood::Refreshed;
    }
    let latest_act = vis.iter().filter_map(|s| s.last_activity).max();
    match latest_act {
        Some(ts) if now_ts - ts <= 1200 => EyeMood::Normal,
        _ => EyeMood::Sleepy,
    }
}

fn send_local_toast(title: String, msg: String) {
    thread::spawn(move || {
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            let t = title.replace('\'', "''");
            let m = msg.replace('\'', "''");
            let script = format!(
                "[System.Media.SystemSounds]::Asterisk.Play(); \
                 Add-Type -AssemblyName System.Windows.Forms; \
                 $n = New-Object System.Windows.Forms.NotifyIcon; \
                 $n.Icon = [System.Drawing.SystemIcons]::Information; \
                 $n.Visible = $true; \
                 $n.ShowBalloonTip(4500, '{}', '{}', [System.Windows.Forms.ToolTipIcon]::Info); \
                 Start-Sleep -Milliseconds 4800; $n.Dispose()",
                t, m
            );
            let mut cmd = Command::new("powershell");
            cmd.args(["-NoProfile", "-WindowStyle", "Hidden", "-Command", &script]);
            cmd.creation_flags(0x08000000);
            let _ = cmd.output();
        }
        #[cfg(target_os = "macos")]
        {
            let esc_t = title.replace('\\', "\\\\").replace('"', "\\\"");
            let esc_m = msg.replace('\\', "\\\\").replace('"', "\\\"");
            let _ = Command::new("osascript")
                .args(["-e", &format!("display notification \"{}\" with title \"{}\" sound name \"Glass\"", esc_m, esc_t)])
                .output();
        }
        #[cfg(target_os = "linux")]
        {
            let _ = Command::new("notify-send").args([&title, &msg]).output();
        }
    });
}

fn check_latest_release() -> Option<(String, String)> {
    let mut cmd = Command::new("curl");
    cmd.args(["-fsSL", "--max-time", "6", "-H", "Accept: application/vnd.github+json", RELEASES_API_URL]);
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    let out = cmd.output().ok()?;
    if !out.status.success() {
        return None;
    }
    let text = String::from_utf8(out.stdout).ok()?;
    let v: serde_json::Value = serde_json::from_str(&text).ok()?;
    let tag = v.get("tag_name").and_then(serde_json::Value::as_str)?.trim().to_string();
    let url = v
        .get("html_url")
        .and_then(serde_json::Value::as_str)
        .unwrap_or(RELEASES_PAGE_URL)
        .to_string();
    if tag.is_empty() { None } else { Some((tag, url)) }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ThemeMode {
    Single,
    Gradient,
    Spring,
    Summer,
    Fall,
    Winter,
    Animated,
    Interactive,
}

impl ThemeMode {
    fn label(self) -> &'static str {
        match self {
            ThemeMode::Single => "Single",
            ThemeMode::Gradient => "Gradient",
            ThemeMode::Spring => "Spring",
            ThemeMode::Summer => "Summer",
            ThemeMode::Fall => "Fall",
            ThemeMode::Winter => "Winter",
            ThemeMode::Animated => "Animated",
            ThemeMode::Interactive => "Interactive",
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ChartMode {
    Bar,
    Area,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum BarMode {
    Left,
    Used,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum DashboardStyle {
    Limits,
    Classic,
}

const DAILY_RANGES: [(&str, usize); 6] = [
    ("3D", 3),
    ("5D", 5),
    ("7D", 7),
    ("2W", 14),
    ("1M", 30),
    ("3M", 90),
];

const HEATMAP_RANGES: [(&str, usize); 4] = [
    ("3M", 13),
    ("6M", 26),
    ("9M", 39),
    ("1Y", 53),
];

struct TokenMeterApp {
    timeframe: Timeframe,
    summaries: Vec<AgentSummary>,
    hidden_providers: HashSet<String>,
    show_models: bool,
    show_charts: bool,
    bar_mode: BarMode,
    dashboard_style: DashboardStyle,
    prev_5h_state: HashMap<String, (Option<f32>, Option<i64>)>,
    refreshed_at: HashMap<String, i64>,
    refreshed_agents: HashSet<String>,
    burn_history: HashMap<String, Vec<(i64, f32)>>,
    burn_etas: HashMap<String, Option<f32>>,
    best_provider: Option<String>,
    eye_mood: EyeMood,
    notify_on_refresh: bool,
    edge_peek: bool,
    peek_collapsed: bool,
    compact: bool,
    always_on_top: bool,
    theme_mode: ThemeMode,
    colorblind: bool,
    single_accent: Color32,
    caps: CustomCaps,
    // Daily chart state
    daily_mode: ChartMode,
    daily_days: usize,
    daily_selected_idx: usize,
    daily_filter: Option<String>,
    // Heatmap state
    heatmap_weeks: usize,
    heatmap_filter: Option<String>,
    // Refresh
    last_refresh: Instant,
    rx: Option<Receiver<Vec<AgentSummary>>>,
    live_cli_sync: bool,
    live_cli_quotas: LiveQuotaMap,
    cli_sync_rx: Option<Receiver<LiveQuotaMap>>,
    last_cli_sync_ts: i64,
    update_rx: Option<Receiver<Option<(String, String)>>>,
    available_update: Option<(String, String)>,
    update_status: String,
    start_time: Instant,
    // Header refresh button: Idle -> Sync -> Fetch -> Done -> Idle
    manual_stage: ManualRefreshStage,
    manual_started: Instant,
    manual_synced: Vec<String>,
    manual_refetch_queued: bool,
    manual_error: Option<String>,
    refresh_tooltip: String,
}

impl TokenMeterApp {
    fn new() -> Self {
        let mut app = Self {
            timeframe: Timeframe::FiveH,
            summaries: Vec::new(),
            hidden_providers: HashSet::new(),
            show_models: true,
            show_charts: true,
            bar_mode: BarMode::Left,
            dashboard_style: DashboardStyle::Limits,
            prev_5h_state: HashMap::new(),
            refreshed_at: HashMap::new(),
            refreshed_agents: HashSet::new(),
            burn_history: HashMap::new(),
            burn_etas: HashMap::new(),
            best_provider: None,
            eye_mood: EyeMood::Normal,
            notify_on_refresh: false,
            edge_peek: false,
            peek_collapsed: false,
            compact: false,
            always_on_top: true,
            theme_mode: ThemeMode::Single,
            colorblind: false,
            single_accent: Color32::from_rgb(56, 189, 248),
            caps: CustomCaps::default(),
            daily_mode: ChartMode::Bar,
            daily_days: 7,
            daily_selected_idx: 6,
            daily_filter: None,
            heatmap_weeks: 26, // 6M square default
            heatmap_filter: None,
            last_refresh: Instant::now() - Duration::from_secs(10),
            rx: None,
            live_cli_sync: false,
            live_cli_quotas: HashMap::new(),
            cli_sync_rx: None,
            last_cli_sync_ts: 0,
            update_rx: None,
            available_update: None,
            update_status: String::new(),
            start_time: Instant::now(),
            manual_stage: ManualRefreshStage::Idle,
            manual_started: Instant::now(),
            manual_synced: Vec::new(),
            manual_refetch_queued: false,
            manual_error: None,
            refresh_tooltip: REFRESH_IDLE_TOOLTIP.to_string(),
        };
        app.trigger_refresh();
        app
    }

    fn trigger_refresh(&mut self) {
        if self.rx.is_some() {
            return;
        }
        let tf = self.timeframe;
        let caps = self.caps.clone();
        let live_cli = self.live_cli_quotas.clone();
        let (tx, rx) = mpsc::channel();
        self.rx = Some(rx);
        self.last_refresh = Instant::now();
        thread::spawn(move || {
            let data = collect_all(tf, &caps, &live_cli);
            let _ = tx.send(data);
        });
    }

    /// Header refresh: sync live CLI quota, then re-read local logs.
    fn manual_refresh(&mut self) {
        if self.manual_stage != ManualRefreshStage::Idle {
            return;
        }
        self.manual_stage = ManualRefreshStage::Sync;
        self.manual_started = Instant::now();
        self.manual_synced.clear();
        self.manual_refetch_queued = false;
        self.manual_error = None;
        // A sync already in flight reports through the same receiver.
        self.trigger_cli_sync();
    }

    fn finish_manual_refresh(&mut self) {
        let when = Local::now().format("%H:%M:%S").to_string();
        let (_status, tip) =
            format_manual_refresh_result(&self.manual_synced, self.manual_error.as_deref(), &when);
        self.refresh_tooltip = tip;
        self.manual_stage = ManualRefreshStage::Idle;
        self.manual_refetch_queued = false;
    }

    fn trigger_cli_sync(&mut self) {
        if self.cli_sync_rx.is_some() {
            return;
        }
        let (tx, rx) = mpsc::channel();
        self.cli_sync_rx = Some(rx);
        self.last_cli_sync_ts = Local::now().timestamp();
        thread::spawn(move || {
            let synced = sync_live_cli_quotas();
            let _ = tx.send(synced);
        });
    }

    fn trigger_update_check(&mut self) {
        if self.update_rx.is_some() {
            return;
        }
        self.update_status = "Checking…".into();
        let (tx, rx) = mpsc::channel();
        self.update_rx = Some(rx);
        thread::spawn(move || {
            let _ = tx.send(check_latest_release());
        });
    }

    fn provider_color(&self, agent: &str, default_rgb: [u8; 3]) -> Color32 {
        if self.colorblind {
            match agent {
                "claude" => Color32::from_rgb(230, 159, 0),
                "codex" => Color32::from_rgb(86, 180, 233),
                "gemini" => Color32::from_rgb(204, 121, 167),
                _ => Color32::from_rgb(0, 158, 115),
            }
        } else {
            Color32::from_rgb(default_rgb[0], default_rgb[1], default_rgb[2])
        }
    }

    fn active_accent(&self) -> Color32 {
        match self.theme_mode {
            ThemeMode::Single | ThemeMode::Interactive => self.single_accent,
            ThemeMode::Gradient => Color32::from_rgb(168, 85, 247),
            ThemeMode::Spring => Color32::from_rgb(244, 114, 182),
            ThemeMode::Summer => Color32::from_rgb(251, 191, 36),
            ThemeMode::Fall => Color32::from_rgb(249, 115, 22),
            ThemeMode::Winter => Color32::from_rgb(125, 211, 252),
            ThemeMode::Animated => {
                let t = (self.start_time.elapsed().as_secs_f32() * 0.25) % 1.0;
                hsv_to_color32(t, 0.72, 0.94)
            }
        }
    }

    fn draw_gauge_icon(ui: &mut egui::Ui, accent: Color32) {
        let (rect, _) = ui.allocate_exact_size(Vec2::new(18.0, 15.0), egui::Sense::hover());
        let p = ui.painter();
        let c = Pos2::new(rect.center().x, rect.bottom() - 3.0);
        let r = 6.5_f32;
        let pts: Vec<Pos2> = (0..=14)
            .map(|i| {
                let ang = std::f32::consts::PI * (1.0 - i as f32 / 14.0);
                Pos2::new(c.x + ang.cos() * r, c.y - ang.sin() * r)
            })
            .collect();
        p.add(egui::Shape::line(pts, Stroke::new(1.8_f32, accent)));
        p.line_segment(
            [c, Pos2::new(c.x + 3.8, c.y - 4.8)],
            Stroke::new(1.5_f32, Color32::from_rgb(241, 245, 249)),
        );
        p.circle_filled(c, 1.8, accent);
    }

    fn draw_mascot_eye(ui: &mut egui::Ui, accent: Color32, mood: EyeMood, t_secs: f32, colorblind: bool) {
        let (rect, _) = ui.allocate_exact_size(Vec2::new(13.0, 13.0), egui::Sense::hover());
        let p = ui.painter();
        let c = rect.center();
        let blink_cycle = t_secs % 4.2;
        let blinking = blink_cycle > 4.02;

        if mood == EyeMood::Refreshed && !blinking {
            let col = if colorblind {
                Color32::from_rgb(0, 158, 115)
            } else {
                Color32::from_rgb(74, 222, 128)
            };
            let pts: Vec<Pos2> = (0..=8)
                .map(|i| {
                    let ang = std::f32::consts::PI * (0.15 + 0.70 * (i as f32 / 8.0));
                    Pos2::new(c.x - ang.cos() * 4.6, c.y + 1.5 - ang.sin() * 3.6)
                })
                .collect();
            p.add(egui::Shape::line(pts, Stroke::new(1.7_f32, col)));
            p.circle_filled(Pos2::new(c.x + 4.2, c.y - 3.6), 1.2, Color32::from_rgb(254, 240, 138));
            return;
        }

        if blinking {
            p.line_segment(
                [Pos2::new(c.x - 4.8, c.y), Pos2::new(c.x + 4.8, c.y)],
                Stroke::new(1.4_f32, Color32::from_rgb(148, 163, 184)),
            );
            return;
        }

        if mood == EyeMood::Sleepy {
            p.circle_filled(c, 3.6, Color32::from_rgb(203, 213, 225));
            p.circle_filled(Pos2::new(c.x, c.y + 0.8), 1.4, Color32::from_rgb(100, 116, 139));
            p.rect_filled(
                Rect::from_min_max(Pos2::new(c.x - 5.0, c.y - 4.5), Pos2::new(c.x + 5.0, c.y)),
                CornerRadius::ZERO,
                Color32::from_rgb(15, 18, 24),
            );
            p.line_segment(
                [Pos2::new(c.x - 4.6, c.y), Pos2::new(c.x + 4.6, c.y)],
                Stroke::new(1.2_f32, Color32::from_rgb(148, 163, 184)),
            );
            return;
        }

        let iris_col = if mood == EyeMood::Alert {
            if colorblind {
                Color32::from_rgb(213, 94, 0)
            } else {
                Color32::from_rgb(239, 68, 68)
            }
        } else {
            accent
        };
        p.circle_filled(c, 4.6, Color32::from_rgb(226, 232, 240));
        let gx = (t_secs * 1.1).sin() * 1.6;
        let gy = (t_secs * 0.7).cos() * 0.8;
        let ic = Pos2::new(c.x + gx, c.y + gy);
        p.circle_filled(ic, 2.3, iris_col);
        p.circle_filled(ic, 1.1, Color32::from_rgb(11, 16, 24));
        p.circle_filled(Pos2::new(ic.x - 0.8, ic.y - 0.8), 0.7, Color32::WHITE);
        if mood == EyeMood::Alert {
            p.line_segment(
                [Pos2::new(c.x - 4.5, c.y - 4.2), Pos2::new(c.x + 4.5, c.y - 2.6)],
                Stroke::new(1.3_f32, iris_col),
            );
        }
    }

    fn draw_provider_logo(ui: &mut egui::Ui, kind: &str, color: Color32, size: f32) {
        let (rect, _) = ui.allocate_exact_size(Vec2::new(size, size), egui::Sense::hover());
        let p = ui.painter();
        let c = rect.center();
        let s = size / 16.0;
        match kind {
            "claude" => {
                for i in 0..8 {
                    let ang = (i as f32 * 45.0 + 15.0).to_radians();
                    let r = (if i % 2 == 0 { 6.5 } else { 5.0 }) * s;
                    p.line_segment(
                        [c, Pos2::new(c.x + ang.cos() * r, c.y + ang.sin() * r)],
                        Stroke::new(1.5_f32 * s, color),
                    );
                }
                p.circle_filled(c, 1.8 * s, color);
            }
            "openai" => {
                for i in 0..6 {
                    let ang = (i as f32 * 60.0).to_radians();
                    let center = Pos2::new(c.x + ang.cos() * 3.0 * s, c.y + ang.sin() * 3.0 * s);
                    p.circle_stroke(center, 2.8 * s, Stroke::new(1.2_f32 * s, color));
                }
            }
            "google" => {
                let pts = vec![
                    Pos2::new(c.x, rect.top() + s),
                    Pos2::new(c.x + 2.0 * s, c.y - 2.0 * s),
                    Pos2::new(rect.right() - s, c.y),
                    Pos2::new(c.x + 2.0 * s, c.y + 2.0 * s),
                    Pos2::new(c.x, rect.bottom() - s),
                    Pos2::new(c.x - 2.0 * s, c.y + 2.0 * s),
                    Pos2::new(rect.left() + s, c.y),
                    Pos2::new(c.x - 2.0 * s, c.y - 2.0 * s),
                ];
                p.add(egui::Shape::convex_polygon(pts, color, Stroke::NONE));
            }
            _ => {
                p.circle_filled(c, 4.5 * s, color);
            }
        }
    }

    fn draw_daily_chart(&mut self, ui: &mut egui::Ui, accent: Color32) {
        let bg_card = Color32::from_rgb(22, 27, 36);
        let text_muted = Color32::from_rgb(100, 116, 139);

        let card_frame = egui::Frame::new()
            .fill(bg_card)
            .stroke(Stroke::new(PANEL_BORDER_W, Color32::from_rgb(36, 44, 62)))
            .corner_radius(CornerRadius::same(PANEL_RADIUS))
            .inner_margin(egui::Margin::same(8));

        card_frame.show(ui, |ui| {
            let today = Local::now().date_naive();
            let n = self.daily_days;
            if self.daily_selected_idx >= n {
                self.daily_selected_idx = n - 1;
            }
            let days: Vec<_> = (0..n)
                .map(|i| today - ChronoDuration::days((n - 1 - i) as i64))
                .collect();

            let visible_all: Vec<&AgentSummary> = self
                .summaries
                .iter()
                .filter(|s| !self.hidden_providers.contains(&s.agent))
                .collect();

            let active_list: Vec<&AgentSummary> = match &self.daily_filter {
                Some(f) => visible_all.iter().copied().filter(|s| &s.agent == f).collect(),
                None => visible_all.clone(),
            };

            let mut day_totals = vec![0u64; n];
            let mut day_stacks: Vec<Vec<(&AgentSummary, u64)>> = vec![Vec::new(); n];
            for (i, d) in days.iter().enumerate() {
                let dk = d.format("%Y-%m-%d").to_string();
                for s in &active_list {
                    let v = *s.daily_tokens.get(&dk).unwrap_or(&0);
                    if v > 0 {
                        day_stacks[i].push((s, v));
                        day_totals[i] += v;
                    }
                }
            }

            let sel_day = days[self.daily_selected_idx];
            let sel_tot = day_totals[self.daily_selected_idx];

            // Header row
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new("DAILY USAGE")
                        .strong()
                        .size(10.5)
                        .color(Color32::from_rgb(148, 163, 184)),
                );
                if ui
                    .selectable_label(self.daily_mode == ChartMode::Bar, RichText::new("Bar").size(10.0))
                    .clicked()
                {
                    self.daily_mode = ChartMode::Bar;
                }
                if ui
                    .selectable_label(self.daily_mode == ChartMode::Area, RichText::new("Area").size(10.0))
                    .clicked()
                {
                    self.daily_mode = ChartMode::Area;
                }
                if ui
                    .selectable_label(self.daily_filter.is_none(), RichText::new("All").size(10.0))
                    .clicked()
                {
                    self.daily_filter = None;
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    ui.label(
                        RichText::new(format!(
                            "{} · {}",
                            sel_day.format("%b %e").to_string().trim(),
                            format_tokens(sel_tot)
                        ))
                        .monospace()
                        .strong()
                        .size(10.5)
                        .color(Color32::WHITE),
                    );
                });
            });

            // Range pills
            ui.columns(DAILY_RANGES.len(), |cols| {
                for (i, &(lbl, rdays)) in DAILY_RANGES.iter().enumerate() {
                    let active = self.daily_days == rdays;
                    if cols[i]
                        .add(
                            egui::Button::new(RichText::new(lbl).size(9.5))
                                .fill(if active {
                                    Color32::from_rgb(44, 54, 74)
                                } else {
                                    Color32::from_rgb(27, 33, 46)
                                })
                                .min_size(Vec2::new(cols[i].available_width(), 18.0)),
                        )
                        .clicked()
                    {
                        self.daily_days = rdays;
                        self.daily_selected_idx = rdays - 1;
                    }
                }
            });

            ui.add_space(4.0);

            // Plot canvas
            let desired = Vec2::new(ui.available_width(), 74.0);
            let (rect, resp) = ui.allocate_exact_size(desired, egui::Sense::click());
            let p = ui.painter();
            let pad_l = 32.0_f32;
            let pad_r = 6.0_f32;
            let pad_t = 12.0_f32;
            let pad_b = 18.0_f32;
            let plot = Rect::from_min_max(
                Pos2::new(rect.left() + pad_l, rect.top() + pad_t),
                Pos2::new(rect.right() - pad_r, rect.bottom() - pad_b),
            );
            let max_v = (*day_totals.iter().max().unwrap_or(&1)).max(1) as f32;
            let col_w = plot.width() / n as f32;

            if resp.clicked() {
                if let Some(pos) = resp.interact_pointer_pos() {
                    let idx = ((pos.x - plot.left()) / col_w).floor() as isize;
                    if idx >= 0 && (idx as usize) < n {
                        self.daily_selected_idx = idx as usize;
                    }
                }
            }

            // Baseline
            p.line_segment(
                [Pos2::new(plot.left(), plot.bottom()), Pos2::new(plot.right(), plot.bottom())],
                Stroke::new(1.0_f32, Color32::from_rgb(35, 42, 58)),
            );

            let mut pts = Vec::with_capacity(n);
            for i in 0..n {
                let cx = plot.left() + col_w * (i as f32 + 0.5);
                let top_y = plot.bottom() - (day_totals[i] as f32 / max_v) * plot.height();
                pts.push(Pos2::new(cx, top_y));
            }

            if self.daily_mode == ChartMode::Area && pts.len() >= 2 {
                let line_col = if active_list.len() == 1 {
                    self.provider_color(&active_list[0].agent, active_list[0].accent_rgb)
                } else {
                    accent
                };
                for i in 0..(pts.len() - 1) {
                    let p0 = pts[i];
                    let p1 = pts[i + 1];
                    let quad = vec![
                        p0,
                        p1,
                        Pos2::new(p1.x, plot.bottom()),
                        Pos2::new(p0.x, plot.bottom()),
                    ];
                    p.add(egui::Shape::convex_polygon(
                        quad,
                        line_col.gamma_multiply(0.22),
                        Stroke::NONE,
                    ));
                }
                p.add(egui::Shape::line(pts.clone(), Stroke::new(2.0_f32, line_col)));
                for (i, &pt) in pts.iter().enumerate() {
                    if n <= 14 || i == self.daily_selected_idx {
                        p.circle_filled(
                            pt,
                            if i == self.daily_selected_idx { 3.5 } else { 2.0 },
                            if i == self.daily_selected_idx { Color32::WHITE } else { line_col },
                        );
                    }
                }
            } else {
                let bar_w = (col_w * 0.62).clamp(2.0, 24.0);
                for i in 0..n {
                    let cx = pts[i].x;
                    let mut cur_y = plot.bottom();
                    for (s, v) in &day_stacks[i] {
                        let sh = ((*v as f32 / max_v) * plot.height()).max(1.5);
                        let y0 = (cur_y - sh).max(plot.top());
                        let col = self.provider_color(&s.agent, s.accent_rgb);
                        p.rect_filled(
                            Rect::from_min_max(Pos2::new(cx - bar_w / 2.0, y0), Pos2::new(cx + bar_w / 2.0, cur_y)),
                            CornerRadius::ZERO,
                            col,
                        );
                        cur_y = y0;
                    }
                }
            }

            // Selected marker triangle
            let scx = pts[self.daily_selected_idx].x;
            p.add(egui::Shape::convex_polygon(
                vec![
                    Pos2::new(scx, plot.bottom() + 3.0),
                    Pos2::new(scx - 3.5, plot.bottom() + 8.0),
                    Pos2::new(scx + 3.5, plot.bottom() + 8.0),
                ],
                accent,
                Stroke::NONE,
            ));

            // Clickable provider icon share pills
            ui.add_space(3.0);
            let sel_dk = sel_day.format("%Y-%m-%d").to_string();
            let all_sel_tot: u64 = visible_all
                .iter()
                .map(|s| *s.daily_tokens.get(&sel_dk).unwrap_or(&0))
                .sum();
            let pill_items: Vec<(String, String, u64, Color32)> = visible_all
                .iter()
                .take(3)
                .map(|s| {
                    let v = *s.daily_tokens.get(&sel_dk).unwrap_or(&0);
                    let pcol = self.provider_color(&s.agent, s.accent_rgb);
                    (s.agent.clone(), s.logo_kind.clone(), v, pcol)
                })
                .collect();
            let cols_n = pill_items.len().clamp(1, 3);
            ui.columns(cols_n, |cols| {
                for (idx, (agent, logo_kind, v, pcol)) in pill_items.iter().enumerate() {
                    let pct = if all_sel_tot > 0 {
                        (*v as f64 / all_sel_tot as f64) * 100.0
                    } else {
                        0.0
                    };
                    let is_sel = self.daily_filter.as_deref() == Some(agent.as_str());
                    let resp = egui::Frame::new()
                        .fill(if is_sel {
                            blend_color(bg_card, *pcol, 0.25)
                        } else {
                            Color32::from_rgb(29, 36, 50)
                        })
                        .stroke(if is_sel {
                            Stroke::new(1.0_f32, *pcol)
                        } else {
                            Stroke::NONE
                        })
                        .inner_margin(egui::Margin::symmetric(5, 3))
                        .show(&mut cols[idx], |ui| {
                            ui.horizontal(|ui| {
                                Self::draw_provider_logo(ui, logo_kind, *pcol, 12.0);
                                ui.label(
                                    RichText::new(format!("{:.0}%", pct))
                                        .monospace()
                                        .strong()
                                        .size(10.0)
                                        .color(Color32::WHITE),
                                );
                                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                    ui.label(
                                        RichText::new(format_tokens(*v))
                                            .monospace()
                                            .size(9.5)
                                            .color(text_muted),
                                    );
                                });
                            });
                        })
                        .response
                        .interact(egui::Sense::click());
                    if resp.clicked() {
                        if is_sel {
                            self.daily_filter = None;
                        } else {
                            self.daily_filter = Some(agent.clone());
                        }
                    }
                }
            });
        });
    }

    fn draw_heatmap(&mut self, ui: &mut egui::Ui) {
        let bg_card = Color32::from_rgb(22, 27, 36);
        let text_muted = Color32::from_rgb(100, 116, 139);

        let card_frame = egui::Frame::new()
            .fill(bg_card)
            .stroke(Stroke::new(PANEL_BORDER_W, Color32::from_rgb(36, 44, 62)))
            .corner_radius(CornerRadius::same(PANEL_RADIUS))
            .inner_margin(egui::Margin::same(8));

        card_frame.show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new("ACTIVITY")
                        .strong()
                        .size(10.5)
                        .color(Color32::from_rgb(148, 163, 184)),
                );
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    for (agent, kind, rgb) in [
                        ("gemini", "google", [76, 139, 245]),
                        ("codex", "openai", [16, 163, 127]),
                        ("claude", "claude", [224, 122, 95]),
                    ] {
                        let active = self.heatmap_filter.as_deref() == Some(agent);
                        let pcol = self.provider_color(agent, rgb);
                        let r = egui::Frame::new()
                            .fill(if active {
                                Color32::from_rgb(44, 54, 74)
                            } else {
                                Color32::from_rgb(27, 33, 46)
                            })
                            .stroke(if active { Stroke::new(1.0_f32, pcol) } else { Stroke::NONE })
                            .inner_margin(egui::Margin::same(3))
                            .show(ui, |ui| {
                                Self::draw_provider_logo(ui, kind, pcol, 11.0);
                            })
                            .response
                            .interact(egui::Sense::click());
                        if r.clicked() {
                            self.heatmap_filter = Some(agent.to_string());
                        }
                    }
                    if ui
                        .selectable_label(self.heatmap_filter.is_none(), RichText::new("All").size(10.0))
                        .clicked()
                    {
                        self.heatmap_filter = None;
                    }
                });
            });

            // 3M | 6M | 9M | 1Y range pills
            ui.columns(HEATMAP_RANGES.len(), |cols| {
                for (i, &(lbl, wks)) in HEATMAP_RANGES.iter().enumerate() {
                    let active = self.heatmap_weeks == wks;
                    if cols[i]
                        .add(
                            egui::Button::new(RichText::new(lbl).size(9.5))
                                .fill(if active {
                                    Color32::from_rgb(44, 54, 74)
                                } else {
                                    Color32::from_rgb(27, 33, 46)
                                })
                                .min_size(Vec2::new(cols[i].available_width(), 18.0)),
                        )
                        .clicked()
                    {
                        self.heatmap_weeks = wks;
                    }
                }
            });

            ui.add_space(4.0);

            let mut daily: HashMap<String, u64> = HashMap::new();
            for s in &self.summaries {
                if let Some(ref f) = self.heatmap_filter {
                    if &s.agent != f {
                        continue;
                    }
                }
                for (dk, &v) in &s.daily_tokens {
                    *daily.entry(dk.clone()).or_insert(0) += v;
                }
            }

            let today = Local::now().date_naive();
            let monday_this_week =
                today - ChronoDuration::days(today.weekday().num_days_from_monday() as i64);
            let start_monday = monday_this_week - ChronoDuration::weeks((self.heatmap_weeks - 1) as i64);

            let mut vals: Vec<u64> = Vec::new();
            let mut total_range = 0u64;
            for wk in 0..self.heatmap_weeks {
                for dow in 0..7 {
                    let d = start_monday + ChronoDuration::days((wk * 7 + dow) as i64);
                    if d > today {
                        continue;
                    }
                    let v = *daily.get(&d.format("%Y-%m-%d").to_string()).unwrap_or(&0);
                    total_range += v;
                    if v > 0 {
                        vals.push(v);
                    }
                }
            }
            vals.sort_unstable();
            let (q1, q2, q3) = if vals.is_empty() {
                (1, 1, 1)
            } else {
                (
                    vals[vals.len() / 4],
                    vals[vals.len() / 2],
                    vals[(vals.len() * 3) / 4],
                )
            };

            let empty = Color32::from_rgb(19, 23, 32);
            let ramp = if self.colorblind && self.heatmap_filter.is_none() {
                [
                    empty,
                    Color32::from_rgb(30, 78, 121),
                    Color32::from_rgb(43, 140, 190),
                    Color32::from_rgb(123, 204, 196),
                    Color32::from_rgb(240, 228, 66),
                ]
            } else {
                let peak = match self.heatmap_filter.as_deref() {
                    Some("claude") => self.provider_color("claude", [224, 122, 95]),
                    Some("codex") => self.provider_color("codex", [16, 163, 127]),
                    Some("gemini") => self.provider_color("gemini", [76, 139, 245]),
                    _ => Color32::from_rgb(34, 197, 94),
                };
                [
                    empty,
                    blend_color(empty, peak, 0.30),
                    blend_color(empty, peak, 0.55),
                    blend_color(empty, peak, 0.80),
                    peak,
                ]
            };

            let avail_w = ui.available_width();
            let gap = 2.5_f32;
            let cell = if self.heatmap_weeks == 26 {
                ((avail_w - gap * 25.0) / 26.0).clamp(8.0, 12.0)
            } else if self.heatmap_weeks == 13 {
                12.0
            } else {
                10.5
            };
            let step = cell + gap;
            let grid_w = (self.heatmap_weeks as f32) * step;
            let grid_h = 7.0 * step + 2.0;

            egui::ScrollArea::horizontal()
                .id_salt("heatmap_hscroll")
                .show(ui, |ui| {
                    let (rect, _) =
                        ui.allocate_exact_size(Vec2::new(grid_w.max(avail_w), grid_h), egui::Sense::hover());
                    let p = ui.painter();
                    for wk in 0..self.heatmap_weeks {
                        for dow in 0..7 {
                            let d = start_monday + ChronoDuration::days((wk * 7 + dow) as i64);
                            if d > today {
                                continue;
                            }
                            let v = *daily.get(&d.format("%Y-%m-%d").to_string()).unwrap_or(&0);
                            let lvl = if v == 0 {
                                0
                            } else if v <= q1 {
                                1
                            } else if v <= q2 {
                                2
                            } else if v <= q3 {
                                3
                            } else {
                                4
                            };
                            let tl = Pos2::new(
                                rect.left() + wk as f32 * step,
                                rect.top() + dow as f32 * step,
                            );
                            p.rect_filled(
                                Rect::from_min_size(tl, Vec2::new(cell, cell)),
                                CornerRadius::same(1),
                                ramp[lvl],
                            );
                        }
                    }
                });

            ui.label(
                RichText::new(format!("Total: {}", format_tokens(total_range)))
                    .size(9.5)
                    .color(text_muted),
            );
        });
    }
}

fn blend_color(a: Color32, b: Color32, t: f32) -> Color32 {
    let t = t.clamp(0.0, 1.0);
    let mix = |x: u8, y: u8| -> u8 { (x as f32 + (y as f32 - x as f32) * t).round() as u8 };
    Color32::from_rgb(mix(a.r(), b.r()), mix(a.g(), b.g()), mix(a.b(), b.b()))
}

fn relative_luminance(c: Color32) -> f32 {
    let lin = |u: u8| -> f32 {
        let s = u as f32 / 255.0;
        if s <= 0.03928 { s / 12.92 } else { ((s + 0.055) / 1.055).powf(2.4) }
    };
    0.2126 * lin(c.r()) + 0.7152 * lin(c.g()) + 0.0722 * lin(c.b())
}

fn contrast_ratio(a: Color32, b: Color32) -> f32 {
    let la = relative_luminance(a);
    let lb = relative_luminance(b);
    let (hi, lo) = if la >= lb { (la, lb) } else { (lb, la) };
    (hi + 0.05) / (lo + 0.05)
}

fn ensure_contrast(fg: Color32, bg: Color32, min_ratio: f32) -> Color32 {
    if contrast_ratio(fg, bg) >= min_ratio {
        return fg;
    }
    let mut target = if relative_luminance(bg) < 0.35 {
        Color32::from_rgb(241, 245, 249)
    } else {
        Color32::from_rgb(15, 23, 42)
    };
    if contrast_ratio(target, bg) < min_ratio {
        target = if relative_luminance(bg) < 0.35 { Color32::WHITE } else { Color32::BLACK };
    }
    let (mut lo, mut hi) = (0.0_f32, 1.0_f32);
    let mut best = target;
    for _ in 0..14 {
        let mid = (lo + hi) * 0.5;
        let cand = blend_color(fg, target, mid);
        if contrast_ratio(cand, bg) >= min_ratio {
            best = cand;
            hi = mid;
        } else {
            lo = mid;
        }
    }
    best
}

fn paint_reinforced_corners(painter: &egui::Painter, rect: Rect, radius: f32, col: Color32, width: f32) {
    let r = radius.min(rect.width() * 0.25).min(rect.height() * 0.25);
    let corners = [
        (Pos2::new(rect.left() + r, rect.top() + r), std::f32::consts::PI, 1.5 * std::f32::consts::PI),
        (Pos2::new(rect.right() - r, rect.top() + r), 1.5 * std::f32::consts::PI, 2.0 * std::f32::consts::PI),
        (Pos2::new(rect.right() - r, rect.bottom() - r), 0.0, 0.5 * std::f32::consts::PI),
        (Pos2::new(rect.left() + r, rect.bottom() - r), 0.5 * std::f32::consts::PI, std::f32::consts::PI),
    ];
    for (center, a0, a1) in corners {
        let pts: Vec<Pos2> = (0..=10)
            .map(|i| {
                let ang = a0 + (a1 - a0) * (i as f32 / 10.0);
                Pos2::new(center.x + ang.cos() * r, center.y + ang.sin() * r)
            })
            .collect();
        painter.add(egui::Shape::line(pts, Stroke::new(width, col)));
    }
}

fn format_compact_eta(resets_at: Option<i64>) -> Option<String> {
    let ts = resets_at?;
    let diff = (ts - Local::now().timestamp()).max(0);
    if diff >= 86400 {
        Some(format!("{}d {}h", diff / 86400, (diff % 86400) / 3600))
    } else if diff >= 3600 {
        Some(format!("{}h {}m", diff / 3600, (diff % 3600) / 60))
    } else {
        Some(format!("{}m", (diff / 60).max(1)))
    }
}

fn hsv_to_color32(h: f32, s: f32, v: f32) -> Color32 {
    let i = (h * 6.0).floor() as i32;
    let f = h * 6.0 - i as f32;
    let p = v * (1.0 - s);
    let q = v * (1.0 - f * s);
    let t = v * (1.0 - (1.0 - f) * s);
    let (r, g, b) = match i.rem_euclid(6) {
        0 => (v, t, p),
        1 => (q, v, p),
        2 => (p, v, t),
        3 => (p, q, v),
        4 => (t, p, v),
        _ => (v, p, q),
    };
    Color32::from_rgb((r * 255.0) as u8, (g * 255.0) as u8, (b * 255.0) as u8)
}

impl eframe::App for TokenMeterApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        if let Some(rx) = &self.update_rx {
            if let Ok(res) = rx.try_recv() {
                self.update_rx = None;
                if let Some((tag, url)) = res {
                    if parse_version_tuple(&tag) > parse_version_tuple(APP_VERSION) {
                        self.available_update = Some((tag.clone(), url));
                        self.update_status = format!("Update {} ready", tag);
                    } else {
                        self.available_update = None;
                        self.update_status = format!("Up to date (v{})", APP_VERSION);
                    }
                } else {
                    self.update_status = "Check offline".into();
                }
            }
        }
        if let Some(rx) = &self.cli_sync_rx {
            if let Ok(synced) = rx.try_recv() {
                let synced_names: Vec<String> = synced
                    .iter()
                    .filter(|(_, (a, b))| a.is_some() || b.is_some())
                    .map(|(k, _)| k.clone())
                    .collect();
                for (k, v) in synced {
                    self.live_cli_quotas.insert(k, v);
                }
                self.cli_sync_rx = None;
                if self.manual_stage == ManualRefreshStage::Sync {
                    self.manual_synced = synced_names;
                    self.manual_stage = ManualRefreshStage::Fetch;
                    if self.rx.is_some() {
                        // The fetch in flight started before the sync finished; fetch again after it.
                        self.manual_refetch_queued = true;
                    }
                }
                self.trigger_refresh();
            }
        }
        if self.live_cli_sync && self.cli_sync_rx.is_none() {
            let gem_last = self.summaries.iter().filter(|s| s.agent == "gemini").filter_map(|s| s.last_activity).max();
            if should_auto_sync_cli(Local::now().timestamp(), self.last_cli_sync_ts, gem_last) {
                self.trigger_cli_sync();
            }
        }
        if let Some(rx) = &self.rx {
            if let Ok(data) = rx.try_recv() {
                let now_ts = Local::now().timestamp();
                let mut refreshed_now = HashSet::new();
                for s in &data {
                    let (prev_avail, prev_reset) = self
                        .prev_5h_state
                        .get(&s.agent)
                        .copied()
                        .unwrap_or((None, None));
                    let (is_ref, new_ts) = is_recently_refreshed_5h(
                        s.avail_5h_pct,
                        s.resets_5h_at,
                        now_ts,
                        prev_avail,
                        prev_reset,
                        self.refreshed_at.get(&s.agent).copied(),
                    );
                    if let Some(ts) = new_ts {
                        self.refreshed_at.insert(s.agent.clone(), ts);
                    } else {
                        self.refreshed_at.remove(&s.agent);
                    }
                    if is_ref {
                        refreshed_now.insert(s.agent.clone());
                    }
                    if self.notify_on_refresh
                        && s.avail_5h_pct.map_or(false, |a| a >= 99.5)
                        && prev_avail.map_or(false, |pa| pa < 95.0)
                    {
                        send_local_toast(
                            "Quota Refreshed to 100%".into(),
                            format!("{} 5-hour quota just refreshed — ready to build!", s.display_name),
                        );
                    }
                    let hist = self.burn_history.entry(s.agent.clone()).or_default();
                    if let Some(a) = s.avail_5h_pct {
                        let push_it = hist
                            .last()
                            .map_or(true, |(lt, lp)| (now_ts - *lt) >= 15 || (*lp - a).abs() >= 0.1);
                        if push_it {
                            hist.push((now_ts, a));
                        }
                        hist.retain(|(t, _)| now_ts - *t <= 1800);
                    }
                    let eta = compute_burn_eta_minutes(hist, now_ts);
                    self.burn_etas.insert(s.agent.clone(), eta);
                    self.prev_5h_state
                        .insert(s.agent.clone(), (s.avail_5h_pct, s.resets_5h_at));
                }
                self.refreshed_agents = refreshed_now;
                self.best_provider = select_best_provider(&data, &self.hidden_providers);
                let fast_burn = data.iter().any(|s| {
                    !self.hidden_providers.contains(&s.agent)
                        && self.burn_etas.get(&s.agent).copied().flatten().map_or(false, |eta| {
                            s.resets_5h_at.map_or(false, |r| eta < ((r - now_ts) as f32 / 60.0).max(1.0))
                        })
                });
                self.eye_mood = compute_mascot_eye_mood(
                    &data,
                    &self.hidden_providers,
                    &self.refreshed_agents,
                    now_ts,
                    fast_burn,
                );
                self.summaries = data;
                self.rx = None;
                if self.manual_stage == ManualRefreshStage::Fetch {
                    if self.manual_refetch_queued {
                        self.manual_refetch_queued = false;
                        self.trigger_refresh();
                    } else {
                        self.manual_stage = ManualRefreshStage::Done;
                    }
                }
            }
        }
        if self.manual_stage != ManualRefreshStage::Idle {
            let elapsed = self.manual_started.elapsed();
            if elapsed > REFRESH_TIMEOUT {
                self.manual_error = Some("timed out".to_string());
                self.finish_manual_refresh();
            } else if self.manual_stage == ManualRefreshStage::Done && elapsed >= REFRESH_MIN_SPIN {
                self.finish_manual_refresh();
            } else {
                ctx.request_repaint_after(Duration::from_millis(120));
            }
        }
        if self.last_refresh.elapsed() >= Duration::from_secs(3) {
            self.trigger_refresh();
        }
        let has_critical = self.summaries.iter().any(|s| {
            !self.hidden_providers.contains(&s.agent)
                && (s.avail_5h_pct.map_or(false, |a| a < 20.0)
                    || s.avail_7d_pct.map_or(false, |a| a < 20.0))
        });
        if self.theme_mode == ThemeMode::Animated || has_critical || self.available_update.is_some() {
            ctx.request_repaint_after(Duration::from_millis(50));
        } else {
            ctx.request_repaint_after(Duration::from_millis(500));
        }
        let upd_t = 0.5 + 0.5 * (self.start_time.elapsed().as_secs_f32() * 3.0).sin();
        let upd_col = blend_color(
            Color32::from_rgb(74, 222, 128),
            Color32::from_rgb(240, 253, 244),
            upd_t,
        );
        let flash_t = 0.5 + 0.5 * (self.start_time.elapsed().as_secs_f32() * 6.0).sin();
        let flash_red = if self.colorblind {
            blend_color(Color32::from_rgb(110, 44, 0), Color32::from_rgb(213, 94, 0), flash_t)
        } else {
            blend_color(Color32::from_rgb(127, 29, 29), Color32::from_rgb(239, 68, 68), flash_t)
        };

        let raw_accent = self.active_accent();
        let bg_root = Color32::from_rgb(15, 18, 24);
        let bg_card = Color32::from_rgb(22, 27, 36);
        let text_muted = Color32::from_rgb(100, 116, 139);
        let accent = ensure_contrast(raw_accent, bg_root, 4.8);
        let border_col = ensure_contrast(raw_accent.gamma_multiply(0.65), bg_root, 2.4);

        let panel_frame = egui::Frame::new()
            .fill(bg_root)
            .stroke(Stroke::new(1.1_f32, border_col))
            .corner_radius(CornerRadius::same(8))
            .inner_margin(egui::Margin::same(10));

        egui::CentralPanel::default().frame(panel_frame).show(ctx, |ui| {
            // Optional Edge Auto-Hide Peek: collapse to a thin hoverable strip when pointer leaves
            if self.edge_peek {
                let hovered = ctx.input(|i| i.pointer.has_pointer());
                if !hovered && !self.peek_collapsed && !self.compact {
                    self.peek_collapsed = true;
                    ctx.send_viewport_cmd(egui::ViewportCommand::InnerSize(Vec2::new(396.0, 34.0)));
                } else if hovered && self.peek_collapsed {
                    self.peek_collapsed = false;
                    let target_h = if self.compact { 104.0 } else { 820.0 };
                    ctx.send_viewport_cmd(egui::ViewportCommand::InnerSize(Vec2::new(396.0, target_h)));
                }
            } else if self.peek_collapsed {
                self.peek_collapsed = false;
            }
            // Reinforced thicker curved borders at the 4 rounded corners
            let full_rect = ui.max_rect().expand(9.5);
            paint_reinforced_corners(ui.painter(), full_rect, 8.0, border_col, 2.8);
            // Header
            let header_resp = ui
                .horizontal(|ui| {
                    Self::draw_gauge_icon(ui, accent);
                    ui.spacing_mut().item_spacing.x = 1.0;
                    ui.label(
                        RichText::new("T")
                            .strong()
                            .size(12.0)
                            .color(Color32::from_rgb(241, 245, 249)),
                    );
                    Self::draw_mascot_eye(
                        ui,
                        accent,
                        self.eye_mood,
                        self.start_time.elapsed().as_secs_f32(),
                        self.colorblind,
                    );
                    ui.label(
                        RichText::new("KEN METER")
                            .strong()
                            .size(12.0)
                            .color(Color32::from_rgb(241, 245, 249)),
                    );
                    ui.spacing_mut().item_spacing.x = 6.0;
                    ui.label(
                        RichText::new("● 3s")
                            .size(10.0)
                            .color(Color32::from_rgb(34, 197, 94)),
                    );
                    if let Some((tag, url)) = &self.available_update {
                        ui.hyperlink_to(
                            RichText::new("⬆ NEW")
                                .strong()
                                .size(9.5)
                                .color(upd_col),
                            url,
                        )
                        .on_hover_text(format!("New version {} available — click to download", tag));
                    }

                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if ui.small_button("×").on_hover_text("Close Token Meter").clicked() {
                            ctx.send_viewport_cmd(egui::ViewportCommand::Close);
                        }
                        if ui
                            .small_button(if self.compact { "▸" } else { "▾" })
                            .on_hover_text("Toggle compact horizontal 5h view")
                            .clicked()
                        {
                            self.compact = !self.compact;
                            let target_h = if self.compact { 104.0 } else { 820.0 };
                            ctx.send_viewport_cmd(egui::ViewportCommand::InnerSize(Vec2::new(
                                396.0, target_h,
                            )));
                        }
                        if ui
                            .small_button("PIN")
                            .on_hover_text("Toggle always on top")
                            .clicked()
                        {
                            self.always_on_top = !self.always_on_top;
                            ctx.send_viewport_cmd(egui::ViewportCommand::WindowLevel(
                                if self.always_on_top {
                                    egui::WindowLevel::AlwaysOnTop
                                } else {
                                    egui::WindowLevel::Normal
                                },
                            ));
                        }
                        let refresh_label = if self.manual_stage == ManualRefreshStage::Idle {
                            "↻"
                        } else {
                            let idx = (self.manual_started.elapsed().as_millis() / 120) as usize;
                            REFRESH_SPINNER_FRAMES[idx % REFRESH_SPINNER_FRAMES.len()]
                        };
                        if ui
                            .small_button(refresh_label)
                            .on_hover_text(self.refresh_tooltip.clone())
                            .clicked()
                        {
                            self.manual_refresh();
                        }
                        if ui
                            .small_button("VIZ")
                            .on_hover_text("Show / hide daily chart & heatmap")
                            .clicked()
                        {
                            self.show_charts = !self.show_charts;
                        }
                        if ui
                            .small_button("MOD")
                            .on_hover_text("Show / hide per-model breakdown")
                            .clicked()
                        {
                            self.show_models = !self.show_models;
                        }
                        ui.hyperlink_to(
                            RichText::new("🐞")
                                .size(11.5)
                                .color(Color32::from_rgb(203, 213, 225)),
                            ISSUES_CHOOSE_URL,
                        )
                        .on_hover_text("Report a bug or send feedback (GitHub Issues)");
                        ui.menu_button("⚙", |ui| {
                            ui.label(RichText::new("Caps in Millions (0 = hide %)").strong().size(10.0));
                            ui.label(
                                RichText::new("Reads Codex/Orca/Claude local caches (offline).")
                                    .size(9.0)
                                    .color(text_muted),
                            );
                            ui.horizontal(|ui| {
                                ui.label("Claude 5h/Wk:");
                                ui.add(egui::DragValue::new(&mut self.caps.claude_5h_m).speed(5.0));
                                ui.add(egui::DragValue::new(&mut self.caps.claude_7d_m).speed(25.0));
                            });
                            ui.horizontal(|ui| {
                                ui.label("Google 5h/Wk:");
                                ui.add(egui::DragValue::new(&mut self.caps.google_5h_m).speed(5.0));
                                ui.add(egui::DragValue::new(&mut self.caps.google_7d_m).speed(25.0));
                            });
                            ui.horizontal(|ui| {
                                if ui.button("Apply").clicked() {
                                    self.trigger_refresh();
                                    ui.close_menu();
                                }
                                if ui.button("Defaults").clicked() {
                                    self.caps = CustomCaps::default();
                                    self.trigger_refresh();
                                    ui.close_menu();
                                }
                            });
                            ui.separator();
                            ui.horizontal(|ui| {
                                if ui
                                    .checkbox(&mut self.live_cli_sync, "Auto CLI Sync (5-15m)")
                                    .changed()
                                    && self.live_cli_sync
                                {
                                    self.trigger_cli_sync();
                                }
                                if ui.button("Sync Now").clicked() {
                                    self.trigger_cli_sync();
                                    ui.close_menu();
                                }
                            });
                            ui.separator();
                            ui.horizontal(|ui| {
                                ui.label(RichText::new("Bar:").size(9.5).color(text_muted));
                                if ui.selectable_label(self.bar_mode == BarMode::Left, "% Left").clicked() {
                                    self.bar_mode = BarMode::Left;
                                }
                                if ui.selectable_label(self.bar_mode == BarMode::Used, "% Used").clicked() {
                                    self.bar_mode = BarMode::Used;
                                }
                            });
                            ui.horizontal(|ui| {
                                ui.label(RichText::new("Look:").size(9.5).color(text_muted));
                                if ui.selectable_label(self.dashboard_style == DashboardStyle::Limits, "Limits").clicked() {
                                    self.dashboard_style = DashboardStyle::Limits;
                                }
                                if ui.selectable_label(self.dashboard_style == DashboardStyle::Classic, "Classic").clicked() {
                                    self.dashboard_style = DashboardStyle::Classic;
                                }
                            });
                            ui.checkbox(&mut self.notify_on_refresh, "Notify on 100% Refresh");
                            if ui.checkbox(&mut self.edge_peek, "Edge Auto-Hide Peek").changed() && !self.edge_peek {
                                self.peek_collapsed = false;
                            }
                            ui.separator();
                            ui.horizontal(|ui| {
                                ui.label(RichText::new(format!("v{}", APP_VERSION)).size(9.5).color(text_muted));
                                if ui.button("Check Updates").clicked() {
                                    self.trigger_update_check();
                                    ui.close_menu();
                                }
                            });
                        });
                        ui.menu_button("THM▾", |ui| {
                            for m in [
                                ThemeMode::Single,
                                ThemeMode::Gradient,
                                ThemeMode::Spring,
                                ThemeMode::Summer,
                                ThemeMode::Fall,
                                ThemeMode::Winter,
                                ThemeMode::Animated,
                                ThemeMode::Interactive,
                            ] {
                                if ui.selectable_label(self.theme_mode == m, m.label()).clicked() {
                                    self.theme_mode = m;
                                }
                            }
                            ui.separator();
                            ui.checkbox(&mut self.colorblind, "Colorblind-Safe (Okabe-Ito)");
                        });
                        ui.menu_button("AI▾", |ui| {
                            for s in &self.summaries {
                                let mut visible = !self.hidden_providers.contains(&s.agent);
                                let lbl = if s.tier.is_empty() {
                                    s.display_name.clone()
                                } else {
                                    format!("{} ({})", s.display_name, s.tier)
                                };
                                if ui.checkbox(&mut visible, lbl).changed() {
                                    if visible {
                                        self.hidden_providers.remove(&s.agent);
                                    } else {
                                        self.hidden_providers.insert(s.agent.clone());
                                    }
                                }
                            }
                        });
                    });
                })
                .response;

            if header_resp.interact(egui::Sense::drag()).dragged() {
                ctx.send_viewport_cmd(egui::ViewportCommand::StartDrag);
            }

            ui.add_space(6.0);

            if self.compact {
                let vis: Vec<AgentSummary> = self
                    .summaries
                    .iter()
                    .filter(|s| !self.hidden_providers.contains(&s.agent))
                    .cloned()
                    .collect();
                if vis.is_empty() {
                    ui.label(RichText::new("No active providers").size(10.0).color(text_muted));
                } else {
                    ui.columns(vis.len(), |cols| {
                        for (i, s) in vis.iter().enumerate() {
                            let pcol = self.provider_color(&s.agent, s.accent_rgb);
                            let card_frame = egui::Frame::new()
                                .fill(bg_card)
                                .stroke(Stroke::new(PANEL_BORDER_W, Color32::from_rgb(36, 44, 62)))
                                .corner_radius(CornerRadius::same(PANEL_RADIUS))
                                .inner_margin(egui::Margin::same(6));
                            card_frame.show(&mut cols[i], |ui| {
                                ui.horizontal(|ui| {
                                    Self::draw_provider_logo(ui, &s.logo_kind, pcol, 16.0);
                                    ui.with_layout(
                                        egui::Layout::right_to_left(egui::Align::Center),
                                        |ui| {
                                            if let Some(avail) = s.avail_5h_pct {
                                                let disp = if self.bar_mode == BarMode::Left {
                                                    avail
                                                } else {
                                                    (100.0 - avail).clamp(0.0, 100.0)
                                                };
                                                let is_ref = self.refreshed_agents.contains(&s.agent);
                                                let pref = if s.limit_5h_is_live { "" } else { "~" };
                                                let (txt, col) = if avail < 20.0 {
                                                    (format!("! {}{:.0}%", pref, disp), flash_red)
                                                } else if avail <= 25.0 {
                                                    (
                                                        format!("{}{:.0}%", pref, disp),
                                                        if self.colorblind {
                                                            Color32::from_rgb(230, 159, 0)
                                                        } else {
                                                            Color32::from_rgb(245, 158, 11)
                                                        },
                                                    )
                                                } else if is_ref {
                                                    (
                                                        format!("✦ {}{:.0}%", pref, disp),
                                                        Color32::from_rgb(74, 222, 128),
                                                    )
                                                } else if self.best_provider.as_deref() == Some(s.agent.as_str()) {
                                                    (
                                                        format!("★ {}{:.0}%", pref, disp),
                                                        Color32::from_rgb(241, 245, 249),
                                                    )
                                                } else {
                                                    (
                                                        format!("{}{:.0}%", pref, disp),
                                                        Color32::from_rgb(241, 245, 249),
                                                    )
                                                };
                                                ui.label(RichText::new(txt).strong().size(10.5).color(col));
                                            } else {
                                                ui.label(RichText::new("5h").size(9.5).color(text_muted));
                                            }
                                        },
                                    );
                                });
                                ui.add_space(3.0);
                                let ratio = s
                                    .avail_5h_pct
                                    .map(|a| {
                                        let v = if self.bar_mode == BarMode::Left { a } else { 100.0 - a };
                                        (v / 100.0).clamp(0.0, 1.0)
                                    })
                                    .unwrap_or(0.0);
                                let bar_col = match s.avail_5h_pct {
                                    Some(a) if a < 20.0 => flash_red,
                                    Some(a) if a <= 25.0 => {
                                        if self.colorblind {
                                            Color32::from_rgb(230, 159, 0)
                                        } else {
                                            Color32::from_rgb(245, 158, 11)
                                        }
                                    }
                                    _ => pcol,
                                };
                                let (rect, _) = ui.allocate_exact_size(
                                    Vec2::new(ui.available_width(), 4.0),
                                    egui::Sense::hover(),
                                );
                                let p = ui.painter();
                                p.rect_filled(
                                    rect,
                                    CornerRadius::same(2),
                                    Color32::from_rgb(30, 38, 54),
                                );
                                if ratio > 0.0 {
                                    let fw = (rect.width() * ratio).max(2.0);
                                    p.rect_filled(
                                        Rect::from_min_size(rect.min, Vec2::new(fw, 4.0)),
                                        CornerRadius::same(2),
                                        bar_col,
                                    );
                                }
                                // 20% and 50% vertical reference ticks
                                let tick_col = Color32::from_rgba_unmultiplied(226, 232, 240, 140);
                                for frac in [0.20_f32, 0.50_f32] {
                                    let tx = rect.left() + rect.width() * frac;
                                    p.line_segment(
                                        [Pos2::new(tx, rect.top()), Pos2::new(tx, rect.bottom())],
                                        Stroke::new(1.0_f32, tick_col),
                                    );
                                }
                                ui.add_space(3.0);
                                ui.horizontal(|ui| {
                                    ui.label(
                                        RichText::new(format_tokens(s.window_5h_tokens))
                                            .size(8.5)
                                            .color(Color32::from_rgb(148, 163, 184)),
                                    );
                                    if let Some(ts) = s.resets_5h_at {
                                        let diff = (ts - Local::now().timestamp()).max(0);
                                        let eta = if diff >= 3600 {
                                            format!("↺{}h{}m", diff / 3600, (diff % 3600) / 60)
                                        } else {
                                            format!("↺{}m", (diff / 60).max(1))
                                        };
                                        ui.with_layout(
                                            egui::Layout::right_to_left(egui::Align::Center),
                                            |ui| {
                                                ui.label(
                                                    RichText::new(eta).size(8.0).color(text_muted),
                                                );
                                            },
                                        );
                                    }
                                });
                            });
                        }
                    });
                }
                return;
            }

            // Flush timeframe tabs
            ui.columns(5, |cols| {
                for (i, tf) in Timeframe::ALL.iter().enumerate() {
                    let active = self.timeframe == *tf;
                    let btn = egui::Button::new(
                        RichText::new(tf.label())
                            .size(11.0)
                            .color(if active {
                                Color32::WHITE
                            } else {
                                Color32::from_rgb(148, 163, 184)
                            }),
                    )
                    .fill(if active {
                        Color32::from_rgb(44, 54, 74)
                    } else {
                        Color32::from_rgb(27, 33, 46)
                    })
                    .min_size(Vec2::new(cols[i].available_width(), 22.0));
                    if cols[i].add(btn).clicked() {
                        self.timeframe = *tf;
                        self.trigger_refresh();
                    }
                }
            });

            ui.add_space(6.0);

            // Scrollable body (cards + charts)
            let mut grand_total = 0u64;
            let body_h = (ui.available_height() - 22.0).max(120.0);
            egui::ScrollArea::vertical()
                .max_height(body_h)
                .show(ui, |ui| {
                    let summaries_clone = self.summaries.clone();
                    for s in &summaries_clone {
                        if self.hidden_providers.contains(&s.agent) {
                            continue;
                        }
                        grand_total += s.total_tokens;
                        let pcol = self.provider_color(&s.agent, s.accent_rgb);

                        let card_frame = egui::Frame::new()
                            .fill(bg_card)
                            .stroke(Stroke::new(PANEL_BORDER_W, Color32::from_rgb(38, 48, 68)))
                            .corner_radius(CornerRadius::same(PANEL_RADIUS))
                            .inner_margin(egui::Margin::same(8));

                        card_frame.show(ui, |ui| {
                            ui.horizontal(|ui| {
                                Self::draw_provider_logo(ui, &s.logo_kind, pcol, 16.0);
                                ui.label(
                                    RichText::new(&s.display_name)
                                        .strong()
                                        .size(13.0)
                                        .color(Color32::from_rgb(241, 245, 249)),
                                );
                                if !s.tier.is_empty() {
                                    egui::Frame::new()
                                        .fill(Color32::from_rgb(27, 33, 46))
                                        .corner_radius(CornerRadius::same(3))
                                        .inner_margin(egui::Margin::symmetric(5, 1))
                                        .show(ui, |ui| {
                                            ui.label(
                                                RichText::new(&s.tier)
                                                    .strong()
                                                    .size(9.5)
                                                    .color(pcol),
                                            );
                                        });
                                }
                                if self.best_provider.as_deref() == Some(s.agent.as_str()) {
                                    ui.label(
                                        RichText::new("★")
                                            .strong()
                                            .size(11.0)
                                            .color(if self.colorblind {
                                                Color32::from_rgb(0, 158, 115)
                                            } else {
                                                Color32::from_rgb(74, 222, 128)
                                            }),
                                    )
                                    .on_hover_text("Best provider right now — highest available 5-hour headroom");
                                }
                                if self.refreshed_agents.contains(&s.agent) {
                                    egui::Frame::new()
                                        .fill(Color32::from_rgb(20, 83, 45))
                                        .corner_radius(CornerRadius::same(3))
                                        .inner_margin(egui::Margin::symmetric(5, 1))
                                        .show(ui, |ui| {
                                            ui.label(
                                                RichText::new("✦ Refreshed")
                                                    .strong()
                                                    .size(9.0)
                                                    .color(Color32::from_rgb(134, 239, 172)),
                                            );
                                        });
                                }
                                ui.label(
                                    RichText::new(format_relative_time(s.last_activity))
                                        .size(10.0)
                                        .color(text_muted),
                                );
                                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                    ui.label(
                                        RichText::new(format_tokens(s.total_tokens))
                                            .monospace()
                                            .strong()
                                            .size(13.5)
                                            .color(Color32::WHITE),
                                    );
                                });
                            });

                            ui.add_space(4.0);

                            let today_key = Local::now().format("%Y-%m-%d").to_string();
                            let c7_m = match s.agent.as_str() {
                                "claude" => self.caps.claude_7d_m,
                                "gemini" => self.caps.google_7d_m,
                                _ => 0.0,
                            };
                            let wk_guard = compute_weekly_pace_guardrail(s, &today_key, c7_m);
                            let burn_eta = self.burn_etas.get(&s.agent).copied().flatten();

                            for (tag, long_tag, tokens, avail_opt, is_live, resets_at, _win_secs, row_eta, row_guard, as_of) in [
                                ("5h", "5-hour", s.window_5h_tokens, s.avail_5h_pct, s.limit_5h_is_live, s.resets_5h_at, 18000.0_f32, burn_eta, None, s.as_of_5h),
                                ("Wk", "Weekly", s.window_7d_tokens, s.avail_7d_pct, s.limit_7d_is_live, s.resets_7d_at, 604800.0_f32, None, wk_guard, s.as_of_7d),
                            ] {
                                let avail = avail_opt.unwrap_or(0.0).clamp(0.0, 100.0);
                                let used = (100.0 - avail).clamp(0.0, 100.0);
                                let disp_pct = if self.bar_mode == BarMode::Left { avail } else { used };
                                let mode_word = if self.bar_mode == BarMode::Left { "left" } else { "used" };
                                let ratio = (disp_pct / 100.0).clamp(0.0, 1.0);
                                let warn_amb = if self.colorblind {
                                    Color32::from_rgb(240, 228, 66)
                                } else {
                                    Color32::from_rgb(245, 158, 11)
                                };
                                let bar_color = if avail_opt.is_some() && avail < 20.0 {
                                    flash_red
                                } else if avail_opt.is_some() && avail <= 25.0 {
                                    warn_amb
                                } else if self.theme_mode == ThemeMode::Gradient
                                    || self.theme_mode == ThemeMode::Animated
                                {
                                    accent
                                } else {
                                    pcol
                                };

                                if self.dashboard_style == DashboardStyle::Limits {
                                    let sub_bg = blend_color(bg_root, bg_card, 0.35);
                                    egui::Frame::new()
                                        .fill(sub_bg)
                                        .stroke(Stroke::new(SUB_PANEL_BORDER_W, Color32::from_rgb(32, 40, 56)))
                                        .corner_radius(CornerRadius::same(SUB_PANEL_RADIUS))
                                        .inner_margin(egui::Margin::symmetric(8, 5))
                                        .show(ui, |ui| {
                                            ui.horizontal(|ui| {
                                                // Left percentage & window label column (clickable to flip Left/Used)
                                                let mut title_extra = format_tokens(tokens);
                                                let mut title_col = Color32::from_rgb(148, 163, 184);
                                                let mut tip = format!("{}: {:.0}% {} ({})", long_tag, disp_pct, mode_word, format_tokens(tokens));
                                                if let Some(eta) = row_eta {
                                                    let es = format_eta_mins(eta);
                                                    tip.push_str(&format!(" · Burn ETA: {} to 0%", es));
                                                    let hits_wall = resets_at.map_or(false, |r| {
                                                        eta < ((r - Local::now().timestamp()) as f32 / 60.0).max(1.0)
                                                    });
                                                    if hits_wall {
                                                        title_extra = format!("⚡{}→0%", es);
                                                        title_col = warn_amb;
                                                    }
                                                }
                                                if let Some(gp) = row_guard {
                                                    tip.push_str(&format!(" · Weekly guardrail: {:.0}% burned today (>20%/d)", gp));
                                                    title_extra = format!("⚠ {:.0}%/d", gp);
                                                    title_col = warn_amb;
                                                }
                                                let left_resp = ui.vertical(|ui| {
                                                    ui.set_width(94.0);
                                                    ui.label(
                                                        RichText::new(format!("{} · {}", long_tag, title_extra))
                                                            .size(9.0)
                                                            .color(title_col),
                                                    );
                                                    ui.horizontal(|ui| {
                                                        let (big_txt, small_txt, txt_col) = if let Some(_) = avail_opt {
                                                            let alert = if avail < 20.0 { "! " } else { "" };
                                                            let pfx = if is_live { "" } else { "~" };
                                                            let c = if avail <= 25.0 { bar_color } else { Color32::WHITE };
                                                            (format!("{}{}{:.0}%", alert, pfx, disp_pct), mode_word, c)
                                                        } else {
                                                            (format_tokens(tokens), "used", Color32::WHITE)
                                                        };
                                                        ui.label(RichText::new(big_txt).strong().size(15.0).color(txt_col));
                                                        ui.label(RichText::new(small_txt).size(9.5).color(text_muted));
                                                    });
                                                }).response.interact(egui::Sense::click());
                                                if left_resp.on_hover_text("Click to switch between % left and % used").clicked() {
                                                    self.bar_mode = if self.bar_mode == BarMode::Left {
                                                        BarMode::Used
                                                    } else {
                                                        BarMode::Left
                                                    };
                                                }

                                                // Right tall rounded bar with diagonal hatched track, pace marker & ETA pill
                                                let bar_w = ui.available_width().max(80.0);
                                                let (rect, bar_resp) = ui.allocate_exact_size(Vec2::new(bar_w, 20.0), egui::Sense::hover());
                                                bar_resp.on_hover_text(tip);
                                                let p = ui.painter();
                                                let track_bg = blend_color(bg_root, Color32::from_rgb(35, 42, 58), 0.55);
                                                p.rect_filled(rect, CornerRadius::same(4), track_bg);

                                                // Diagonal hatched stripes across unfilled track
                                                let hatch_col = blend_color(track_bg, Color32::WHITE, 0.11);
                                                let bh = rect.height();
                                                let mut sx = rect.left() - bh;
                                                while sx < rect.right() + bh {
                                                    let xa = sx.max(rect.left() + 2.0);
                                                    let xb = (sx + bh).min(rect.right() - 2.0);
                                                    if xb > xa {
                                                        let ya = rect.bottom() - (xa - sx);
                                                        let yb = rect.bottom() - (xb - sx);
                                                        p.line_segment([Pos2::new(xa, ya), Pos2::new(xb, yb)], Stroke::new(1.0_f32, hatch_col));
                                                    }
                                                    sx += 6.0;
                                                }

                                                // Solid fill bar
                                                let fill_w = rect.width() * ratio;
                                                if fill_w > 1.0 {
                                                    let fill_col = if avail_opt.is_some() && avail <= 25.0 {
                                                        bar_color
                                                    } else {
                                                        blend_color(bar_color, bg_card, 0.18)
                                                    };
                                                    p.rect_filled(
                                                        Rect::from_min_size(rect.min, Vec2::new(fill_w.max(4.0), rect.height())),
                                                        CornerRadius::same(4),
                                                        fill_col,
                                                    );
                                                }

                                                // Crisp 20% and 50% (left) / 50% and 80% (used) vertical visual-cue marks
                                                if rect.width() >= 36.0 {
                                                    let ticks = if self.bar_mode == BarMode::Left {
                                                        [0.20_f32, 0.50_f32]
                                                    } else {
                                                        [0.50_f32, 0.80_f32]
                                                    };
                                                    let tick_col = Color32::from_rgba_unmultiplied(226, 232, 240, 220);
                                                    for frac in ticks {
                                                        let tx = (rect.left() + rect.width() * frac).clamp(rect.left() + 2.0, rect.right() - 2.0);
                                                        p.line_segment(
                                                            [Pos2::new(tx, rect.top() + 1.0), Pos2::new(tx, rect.bottom() - 1.0)],
                                                            Stroke::new(1.5_f32, tick_col),
                                                        );
                                                    }
                                                }

                                                // Embedded reset countdown pill on right side of track
                                                if let Some(eta) = format_compact_eta(resets_at) {
                                                    if rect.width() >= 76.0 {
                                                        let pill_txt = format!("↻ {}", eta);
                                                        let pill_w = (pill_txt.len() as f32 * 5.8 + 10.0).clamp(42.0, rect.width() - 8.0);
                                                        let pr = Rect::from_min_max(
                                                            Pos2::new(rect.right() - pill_w - 3.0, rect.top() + 2.5),
                                                            Pos2::new(rect.right() - 3.0, rect.bottom() - 2.5),
                                                        );
                                                        p.rect_filled(pr, CornerRadius::same(3), Color32::from_rgba_unmultiplied(8, 11, 16, 215));
                                                        p.rect_stroke(pr, CornerRadius::same(3), Stroke::new(1.0_f32, Color32::from_rgb(44, 54, 74)), egui::StrokeKind::Inside);
                                                        p.text(
                                                            pr.center(),
                                                            egui::Align2::CENTER_CENTER,
                                                            pill_txt,
                                                            egui::FontId::monospace(8.5),
                                                            Color32::from_rgb(203, 213, 225),
                                                        );
                                                    }
                                                }
                                            });
                                        });
                                    ui.add_space(2.0);
                                } else {
                                    ui.horizontal(|ui| {
                                        ui.label(RichText::new(tag).size(10.5).color(text_muted));
                                        let label_text = if let Some(_) = avail_opt {
                                            let alert = if avail < 20.0 { "! " } else { "" };
                                            let pfx = if is_live { "" } else { "~" };
                                            // A reading that is no longer live says when the server value was taken.
                                            let as_of_txt = match chrono::DateTime::from_timestamp(as_of, 0) {
                                                Some(dt) if !is_live && as_of > 0 => {
                                                    format!(" as of {}", dt.with_timezone(&Local).format("%H:%M"))
                                                }
                                                _ => String::new(),
                                            };
                                            format!("{}{}{:.0}% {} ({}){}", alert, pfx, disp_pct, mode_word, format_tokens(tokens), as_of_txt)
                                        } else {
                                            format_tokens(tokens)
                                        };

                                        let bar_w = (ui.available_width() - 138.0).max(40.0);
                                        let (rect, _) =
                                            ui.allocate_exact_size(Vec2::new(bar_w, 6.0), egui::Sense::hover());
                                        ui.painter().rect_filled(
                                            rect,
                                            CornerRadius::same(2),
                                            Color32::from_rgb(35, 42, 58),
                                        );
                                        let fill_w = rect.width() * ratio;
                                        if fill_w > 0.5 {
                                            let fill_rect =
                                                Rect::from_min_size(rect.min, Vec2::new(fill_w, rect.height()));
                                            ui.painter().rect_filled(fill_rect, CornerRadius::same(2), bar_color);
                                        }
                                        let tick_col = Color32::from_rgba_unmultiplied(226, 232, 240, 140);
                                        let ticks = if self.bar_mode == BarMode::Left { [0.20_f32, 0.50_f32] } else { [0.50_f32, 0.80_f32] };
                                        for frac in ticks {
                                            let tx = rect.left() + rect.width() * frac;
                                            ui.painter().line_segment(
                                                [Pos2::new(tx, rect.top()), Pos2::new(tx, rect.bottom())],
                                                Stroke::new(1.0_f32, tick_col),
                                            );
                                        }

                                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                            let lbl_resp = ui.label(
                                                RichText::new(label_text)
                                                    .monospace()
                                                    .size(10.5)
                                                    .color(if avail_opt.is_some() && avail <= 25.0 {
                                                        bar_color
                                                    } else {
                                                        Color32::from_rgb(226, 232, 240)
                                                    }),
                                            ).interact(egui::Sense::click());
                                            if lbl_resp.on_hover_text("Click to switch between % left and % used").clicked() {
                                                self.bar_mode = if self.bar_mode == BarMode::Left {
                                                    BarMode::Used
                                                } else {
                                                    BarMode::Left
                                                };
                                            }
                                        });
                                    });
                                }
                            }

                            // Proportional model highlight chips (4 cols for >=4 models so OpenAI=1 row, Google=2 rows)
                            if self.show_models && !s.model_usage.is_empty() {
                                ui.add_space(2.0);
                                let max_m = s.model_usage.iter().map(|(_, t)| *t).max().unwrap_or(0);
                                let num_cols = if s.model_usage.len() >= 4 { 4 } else { 3 };
                                let min_w = if num_cols == 4 { 72.0 } else { 96.0 };
                                egui::Grid::new(format!("models_{}", s.agent))
                                    .num_columns(num_cols)
                                    .spacing([3.0, 2.0])
                                    .show(ui, |ui| {
                                        for (i, (mname, tok)) in s.model_usage.iter().enumerate() {
                                            let active = *tok > 0 && max_m > 0;
                                            let ratio = if active {
                                                *tok as f32 / max_m as f32
                                            } else {
                                                0.0
                                            };
                                            let fill = if active {
                                                blend_color(bg_card, pcol, 0.14 + 0.30 * ratio)
                                            } else {
                                                Color32::from_rgb(19, 23, 32)
                                            };
                                            let stroke = if active {
                                                Stroke::new(
                                                    1.0_f32,
                                                    blend_color(bg_card, pcol, 0.35 + 0.55 * ratio),
                                                )
                                            } else {
                                                Stroke::NONE
                                            };
                                            egui::Frame::new()
                                                .fill(fill)
                                                .stroke(stroke)
                                                .inner_margin(egui::Margin::symmetric(6, 2))
                                                .show(ui, |ui| {
                                                    ui.set_min_width(min_w);
                                                    ui.horizontal(|ui| {
                                                        ui.label(
                                                            RichText::new(mname).size(10.0).color(
                                                                if active {
                                                                    Color32::WHITE
                                                                } else {
                                                                    Color32::from_rgb(71, 85, 105)
                                                                },
                                                            ),
                                                        );
                                                        ui.with_layout(
                                                            egui::Layout::right_to_left(egui::Align::Center),
                                                            |ui| {
                                                                ui.label(
                                                                    RichText::new(format_tokens(*tok))
                                                                        .monospace()
                                                                        .strong()
                                                                        .size(10.0)
                                                                        .color(if active {
                                                                            Color32::WHITE
                                                                        } else {
                                                                            Color32::from_rgb(71, 85, 105)
                                                                        }),
                                                                );
                                                            },
                                                        );
                                                    });
                                                });
                                            if (i + 1) % num_cols == 0 {
                                                ui.end_row();
                                            }
                                        }
                                    });
                            }

                            // Reset footer
                            ui.add_space(4.0);
                            ui.horizontal(|ui| {
                                ui.label(
                                    RichText::new(format!(
                                        "5h ↻ {}",
                                        format_reset_time_and_eta(s.resets_5h_at, false)
                                    ))
                                    .size(9.5)
                                    .color(text_muted),
                                );
                                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                    ui.label(
                                        RichText::new(format!(
                                            "Wk ↻ {}",
                                            format_reset_time_and_eta(s.resets_7d_at, true)
                                        ))
                                        .size(9.5)
                                        .color(text_muted),
                                    );
                                });
                            });
                        });
                        ui.add_space(5.0);
                    }

                    if self.show_charts {
                        self.draw_daily_chart(ui, accent);
                        ui.add_space(5.0);
                        self.draw_heatmap(ui);
                    }
                });

            // Coding-font quota status banner above Total / Updated
            let provider_avails: Vec<(String, f32)> = self
                .summaries
                .iter()
                .filter(|s| !self.hidden_providers.contains(&s.agent))
                .filter_map(|s| s.avail_5h_pct.map(|p| (s.display_name.clone(), p)))
                .collect();
            let recently_refreshed: Vec<String> = self
                .summaries
                .iter()
                .filter(|s| !self.hidden_providers.contains(&s.agent) && self.refreshed_agents.contains(&s.agent))
                .map(|s| s.display_name.clone())
                .collect();
            let (banner_msg, banner_lvl) = quota_status_message(&provider_avails, &recently_refreshed);
            let banner_col = match banner_lvl {
                5 => {
                    if self.colorblind {
                        Color32::from_rgb(0, 158, 115)
                    } else {
                        Color32::from_rgb(74, 222, 128)
                    }
                }
                0 => {
                    if self.colorblind {
                        Color32::from_rgb(0, 158, 115)
                    } else {
                        Color32::from_rgb(34, 197, 94)
                    }
                }
                1 => accent,
                2 => Color32::from_rgb(241, 245, 249),
                3 => {
                    if self.colorblind {
                        Color32::from_rgb(240, 228, 66)
                    } else {
                        Color32::from_rgb(245, 158, 11)
                    }
                }
                _ => flash_red,
            };
            ui.add_space(4.0);
            egui::Frame::new()
                .fill(bg_card)
                .corner_radius(CornerRadius::same(3))
                .inner_margin(egui::Margin::symmetric(8, 3))
                .show(ui, |ui| {
                    ui.set_width(ui.available_width());
                    ui.label(
                        RichText::new(format!("> {}", banner_msg))
                            .monospace()
                            .strong()
                            .size(10.5)
                            .color(banner_col),
                    );
                });

            // Pinned Footer
            ui.add_space(4.0);
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new(format!(
                        "Total ({}): {}",
                        self.timeframe.label(),
                        format_tokens(grand_total)
                    ))
                    .strong()
                    .size(11.0)
                    .color(Color32::from_rgb(241, 245, 249)),
                );
                if let Some((tag, url)) = &self.available_update {
                    ui.hyperlink_to(
                        RichText::new(format!("⬆ {}", tag))
                            .strong()
                            .size(10.0)
                            .color(Color32::from_rgb(134, 239, 172)),
                        url,
                    );
                } else {
                    ui.label(
                        RichText::new(format!("v{}", APP_VERSION))
                            .monospace()
                            .size(9.0)
                            .color(Color32::from_rgb(71, 85, 105)),
                    );
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let right_txt = if !self.update_status.is_empty() {
                        self.update_status.clone()
                    } else {
                        format!("Updated {}", Local::now().format("%H:%M:%S"))
                    };
                    ui.label(RichText::new(right_txt).size(10.0).color(text_muted));
                });
            });
        });
    }
}

fn main() -> eframe::Result<()> {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([396.0, 820.0])
            .with_min_inner_size([340.0, 96.0])
            .with_decorations(false)
            .with_always_on_top()
            .with_resizable(true),
        ..Default::default()
    };
    eframe::run_native(
        "Token Meter",
        options,
        Box::new(|_cc| Ok(Box::new(TokenMeterApp::new()))),
    )
}

#[cfg(test)]
mod panel_tests {
    use super::*;

    #[test]
    fn panel_constants_match_python() {
        assert_eq!((PANEL_RADIUS, PANEL_BORDER_W), (8, 2.0));
        assert_eq!((SUB_PANEL_RADIUS, SUB_PANEL_BORDER_W), (6, 1.0));
    }
}

#[cfg(test)]
mod refresh_button_tests {
    use super::*;

    #[test]
    fn manual_refresh_reports_synced_providers() {
        let (status, tip) =
            format_manual_refresh_result(&["gemini".to_string()], None, "12:34:56");
        assert_eq!(status, "Updated 12:34:56");
        assert!(tip.contains("live quota synced: Google AI"));
    }

    #[test]
    fn manual_refresh_reports_no_cli() {
        let (_status, tip) = format_manual_refresh_result(&[], None, "01:02:03");
        assert!(tip.contains("no live CLI quota"));
    }

    #[test]
    fn manual_refresh_reports_error() {
        let (status, tip) = format_manual_refresh_result(&[], Some("timed out"), "01:02:03");
        assert_eq!(status, "Refresh failed");
        assert!(tip.contains("timed out"));
    }
}
