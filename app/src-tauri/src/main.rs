// KlipYerOnline desktop. Aplikasi ini cuma UI + peluncur: semua kerja berat (transkrip, LLM,
// render) tetap dijalankan pipeline Python di repo ini (`python -m src.pipeline`), jadi tidak ada
// logika clip yang diduplikasi di Rust. Satu job sekaligus karena GPU-nya cuma 4 GB.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs;
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::UNIX_EPOCH;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, State};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

const CREATE_NO_WINDOW: u32 = 0x0800_0000;

struct Repo {
    root: PathBuf,
    python: PathBuf,
}

#[derive(Clone, Serialize)]
struct Running {
    kind: String,
    label: String,
    pid: u32,
}

#[derive(Default)]
struct Jobs(Arc<Mutex<Option<Running>>>);

#[derive(Clone, Serialize)]
struct LogLine {
    kind: String,
    line: String,
    err: bool,
}

#[derive(Clone, Serialize)]
struct Done {
    kind: String,
    label: String,
    code: Option<i32>,
}

fn no_window(cmd: &mut Command) -> &mut Command {
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    cmd
}

/// Repo = folder yang punya src/pipeline.py. KLIP_ROOT bisa dipakai kalau aplikasinya dipindah.
fn find_root() -> Option<PathBuf> {
    let is_repo = |p: &Path| p.join("src").join("pipeline.py").is_file();
    if let Ok(r) = std::env::var("KLIP_ROOT") {
        let p = PathBuf::from(r);
        if is_repo(&p) {
            return Some(p);
        }
    }
    let starts = [std::env::current_exe().ok(), std::env::current_dir().ok()];
    starts
        .into_iter()
        .flatten()
        .flat_map(|s| s.ancestors().map(Path::to_path_buf).collect::<Vec<_>>())
        .find(|p| is_repo(p))
}

fn find_python(root: &Path) -> PathBuf {
    let venv = root.join(".venv").join("Scripts").join("python.exe");
    if venv.is_file() {
        venv
    } else {
        PathBuf::from("python")
    }
}

fn repo<'a>(state: &'a State<'_, Option<Repo>>) -> Result<&'a Repo, String> {
    state
        .as_ref()
        .ok_or_else(|| "Folder repo KlipYerOnline tidak ketemu. Set KLIP_ROOT ke folder repo.".into())
}

fn runs_ok(cmd: &str, arg: &str) -> bool {
    no_window(Command::new(cmd).arg(arg))
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

/// Nama key di .env yang terisi (isinya tidak pernah dikirim ke UI).
fn env_keys(root: &Path) -> Vec<String> {
    let text = fs::read_to_string(root.join(".env")).unwrap_or_default();
    text.lines()
        .filter_map(|l| {
            let l = l.trim();
            if l.starts_with('#') {
                return None;
            }
            let (k, v) = l.split_once('=')?;
            (!v.trim().trim_matches('"').is_empty()).then(|| k.trim().to_string())
        })
        .collect()
}

#[tauri::command]
fn status(state: State<'_, Option<Repo>>, jobs: State<'_, Jobs>) -> Result<Value, String> {
    let r = repo(&state)?;
    let keys = env_keys(&r.root);
    let mut llm = vec![];
    if keys.iter().any(|k| k == "ANTHROPIC_API_KEY") {
        llm.push("Claude");
    }
    if keys.iter().any(|k| k == "GEMINI_API_KEY") {
        llm.push("Gemini");
    }
    Ok(json!({
        "root": r.root,
        "python": r.python,
        "venv": r.python.is_absolute(),
        "python_ok": runs_ok(&r.python.to_string_lossy(), "--version"),
        "ffmpeg": runs_ok("ffmpeg", "-version"),
        "node": runs_ok("node", "--version"),
        "llm": llm,
        "youtube": r.root.join(".secrets").join("client_secret.json").is_file(),
        "busy": jobs.0.lock().unwrap().clone(),
    }))
}

/// Baca stdout/stderr per baris. Progress bar (tqdm) memakai \r, jadi ambil potongan terakhirnya.
fn pump(app: AppHandle, kind: String, src: impl Read + Send + 'static, err: bool) {
    thread::spawn(move || {
        let mut rd = BufReader::new(src);
        let mut buf = Vec::new();
        while rd.read_until(b'\n', &mut buf).map(|n| n > 0).unwrap_or(false) {
            let text = String::from_utf8_lossy(&buf);
            let line = text.trim_end().rsplit('\r').next().unwrap_or("").trim_end();
            if !line.is_empty() {
                let _ = app.emit("job-log", LogLine { kind: kind.clone(), line: line.into(), err });
            }
            buf.clear();
        }
    });
}

fn spawn_job(app: AppHandle, r: &Repo, jobs: &Jobs, kind: &str, label: String, args: Vec<String>) -> Result<(), String> {
    let mut slot = jobs.0.lock().unwrap();
    if let Some(cur) = slot.as_ref() {
        return Err(format!("Masih ada job jalan: {}", cur.label));
    }
    let mut cmd = Command::new(&r.python);
    cmd.arg("-u")
        .args(&args)
        .current_dir(&r.root)
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = no_window(&mut cmd)
        .spawn()
        .map_err(|e| format!("Gagal menjalankan Python ({}): {e}", r.python.display()))?;
    let run = Running { kind: kind.into(), label, pid: child.id() };
    pump(app.clone(), kind.into(), child.stdout.take().unwrap(), false);
    pump(app.clone(), kind.into(), child.stderr.take().unwrap(), true);
    *slot = Some(run.clone());
    let shared = jobs.0.clone();
    thread::spawn(move || {
        let code = child.wait().ok().and_then(|s| s.code());
        *shared.lock().unwrap() = None;
        let _ = app.emit("job-done", Done { kind: run.kind, label: run.label, code });
    });
    Ok(())
}

#[derive(Deserialize)]
struct PipelineOpts {
    url: String,
    top: u32,
    effects: String,
    quick: bool,
    cuts: bool,
    #[serde(default)]
    layout: Option<String>,
    #[serde(default)]
    captions: Option<String>,
}

/// Nilai pilihan dari UI dicocokkan ke daftar tetap sebelum jadi argumen CLI.
fn choice(value: Option<String>, allowed: &[&str], what: &str) -> Result<Option<String>, String> {
    match value.filter(|v| !v.is_empty()) {
        None => Ok(None),
        Some(v) if allowed.contains(&v.as_str()) => Ok(Some(v)),
        Some(_) => Err(format!("Pilihan {what} tidak dikenal")),
    }
}

#[tauri::command]
fn start_pipeline(app: AppHandle, state: State<'_, Option<Repo>>, jobs: State<'_, Jobs>, opts: PipelineOpts) -> Result<(), String> {
    let r = repo(&state)?;
    let url = opts.url.trim().to_string();
    if !(url.starts_with("https://") || url.starts_with("http://")) || url.chars().any(char::is_whitespace) {
        return Err("Link harus diawali https://".into());
    }
    if !["all", "sfx", "none"].contains(&opts.effects.as_str()) {
        return Err("Pilihan efek tidak dikenal".into());
    }
    let top = opts.top.clamp(1, 50);
    let mut args = vec!["-m".into(), "src.pipeline".into(), url.clone(), "--top".into(), top.to_string(), "--effects".into(), opts.effects];
    if opts.quick {
        args.push("--quick".into());
    }
    if !opts.cuts {
        args.push("--no-cuts".into());
    }
    if let Some(l) = choice(opts.layout, &["auto", "auto-canvas", "canvas", "center"], "layout")? {
        args.extend(["--layout".into(), l]);
    }
    if let Some(c) = choice(opts.captions, &["karaoke", "pop", "standard", "none"], "caption")? {
        args.extend(["--captions".into(), c]);
    }
    spawn_job(app, r, &jobs, "pipeline", url, args)
}

fn valid_id(id: &str) -> bool {
    !id.is_empty() && id.len() <= 64 && id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
}

#[tauri::command]
fn start_upload(app: AppHandle, state: State<'_, Option<Repo>>, jobs: State<'_, Jobs>, video_id: String, privacy: String, only: Option<Vec<u32>>) -> Result<(), String> {
    let r = repo(&state)?;
    if !valid_id(&video_id) {
        return Err("ID video tidak valid".into());
    }
    if !["private", "unlisted", "public"].contains(&privacy.as_str()) {
        return Err("Privasi tidak dikenal".into());
    }
    let mut args = vec!["-m".into(), "src.upload".into(), video_id.clone(), "--privacy".into(), privacy];
    if let Some(only) = only.filter(|o| !o.is_empty()) {
        args.push("--only".into());
        args.push(only.iter().map(u32::to_string).collect::<Vec<_>>().join(","));
    }
    spawn_job(app, r, &jobs, "upload", format!("upload {video_id}"), args)
}

/// Matikan seluruh pohon proses (Python + ffmpeg anaknya).
#[tauri::command]
fn cancel(jobs: State<'_, Jobs>) -> Result<(), String> {
    let pid = jobs.0.lock().unwrap().as_ref().map(|r| r.pid).ok_or("Tidak ada job yang jalan")?;
    no_window(Command::new("taskkill").args(["/PID", &pid.to_string(), "/T", "/F"]))
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|e| e.to_string())?;
    Ok(())
}

fn mtime(p: &Path) -> u64 {
    fs::metadata(p)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

/// Semua out/<id>/clips.json, terbaru dulu. Path absolut tiap clip ditambahkan untuk diputar di UI.
#[tauri::command]
fn projects(state: State<'_, Option<Repo>>) -> Result<Vec<Value>, String> {
    let r = repo(&state)?;
    let Ok(dirs) = fs::read_dir(r.root.join("out")) else { return Ok(vec![]) };
    let mut out = vec![];
    for d in dirs.flatten() {
        let summary = d.path().join("clips.json");
        let Ok(text) = fs::read_to_string(&summary) else { continue };
        let Ok(mut v) = serde_json::from_str::<Value>(&text) else { continue };
        if let Some(clips) = v.get_mut("clips").and_then(Value::as_array_mut) {
            for c in clips {
                let file = c.get("file").and_then(Value::as_str).unwrap_or("").to_string();
                let p = d.path().join(&file);
                c["path"] = json!(p);
                c["exists"] = json!(!file.is_empty() && p.is_file());
            }
        }
        v["id"] = json!(d.file_name().to_string_lossy());
        v["dir"] = json!(d.path());
        v["mtime"] = json!(mtime(&summary));
        out.push(v);
    }
    out.sort_by_key(|v| std::cmp::Reverse(v["mtime"].as_u64().unwrap_or(0)));
    Ok(out)
}

/// Buka link YouTube di browser, atau folder/file hasil di Explorer. Hanya https dan isi out/.
#[tauri::command]
fn open(state: State<'_, Option<Repo>>, target: String) -> Result<(), String> {
    let r = repo(&state)?;
    let mut cmd = Command::new("explorer");
    if target.starts_with("https://") {
        cmd.arg(&target);
    } else {
        let out = r.root.join("out").canonicalize().map_err(|e| e.to_string())?;
        let p = PathBuf::from(&target).canonicalize().map_err(|e| e.to_string())?;
        if !p.starts_with(&out) {
            return Err("Hanya file di folder out/ yang boleh dibuka".into());
        }
        // canonicalize memberi \\?\D:\... yang tidak dimengerti Explorer
        let plain = p.to_string_lossy().trim_start_matches(r"\\?\").to_string();
        if p.is_dir() {
            cmd.arg(&plain);
        } else if p.extension().is_some_and(|e| e.eq_ignore_ascii_case("mp4")) {
            #[cfg(windows)]
            cmd.raw_arg(format!("/select,\"{plain}\""));
        } else {
            return Err("Hanya folder atau file .mp4".into());
        }
    }
    cmd.spawn().map_err(|e| e.to_string())?;
    Ok(())
}

fn main() {
    let repo = find_root().map(|root| Repo { python: find_python(&root), root });
    tauri::Builder::default()
        .setup(|app| {
            if let Some(r) = app.state::<Option<Repo>>().as_ref() {
                let out = r.root.join("out");
                let _ = fs::create_dir_all(&out);
                let _ = app.asset_protocol_scope().allow_directory(&out, true);
            }
            Ok(())
        })
        .manage(repo)
        .manage(Jobs::default())
        .invoke_handler(tauri::generate_handler![status, start_pipeline, start_upload, cancel, projects, open])
        .run(tauri::generate_context!())
        .expect("gagal menjalankan KlipYerOnline");
}
