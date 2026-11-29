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

/// Pasangan KEY=VALUE yang terisi di .env (komentar dan baris kosong dilewati).
fn env_pairs(root: &Path) -> Vec<(String, String)> {
    let text = fs::read_to_string(root.join(".env")).unwrap_or_default();
    text.lines()
        .filter_map(|l| {
            let l = l.trim();
            if l.starts_with('#') {
                return None;
            }
            let (k, v) = l.split_once('=')?;
            let v = v.trim().trim_matches('"').trim_matches('\'');
            (!v.is_empty()).then(|| (k.trim().to_string(), v.to_string()))
        })
        .collect()
}

/// Nama key di .env yang terisi (isinya tidak pernah dikirim ke UI).
fn env_keys(root: &Path) -> Vec<String> {
    env_pairs(root).into_iter().map(|(k, _)| k).collect()
}

// Key .env yang boleh diubah dari halaman Pengaturan. Dua yang pertama rahasia: nilainya tidak pernah dikirim balik.
const ENV_SECRET: [&str; 2] = ["ANTHROPIC_API_KEY", "GEMINI_API_KEY"];
const ENV_PLAIN: [&str; 3] = ["CLIP_LLM_MODEL", "GEMINI_MODEL", "WHISPER_MODEL"];

fn write_atomic(path: &Path, data: &[u8]) -> Result<(), String> {
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    let tmp = path.with_extension("part");
    fs::write(&tmp, data).map_err(|e| e.to_string())?;
    fs::rename(&tmp, path).map_err(|e| e.to_string())
}

fn secrets(root: &Path) -> PathBuf {
    root.join(".secrets")
}

/// Jalankan modul Python kecil (tanpa jendela), ambil stdout sebagai JSON.
fn py_json(r: &Repo, args: &[&str]) -> Result<Value, String> {
    let out = no_window(Command::new(&r.python).arg("-m").args(args).current_dir(&r.root).env("PYTHONUTF8", "1"))
        .stdin(Stdio::null())
        .output()
        .map_err(|e| format!("Gagal menjalankan Python: {e}"))?;
    let text = String::from_utf8_lossy(&out.stdout);
    let v: Value = serde_json::from_str(text.trim()).map_err(|_| {
        let err = String::from_utf8_lossy(&out.stderr);
        format!("Jawaban Python tidak terbaca: {}", err.lines().last().unwrap_or("").trim())
    })?;
    if !out.status.success() {
        return Err(v["error"].as_str().unwrap_or("Gagal").to_string());
    }
    Ok(v)
}

#[tauri::command]
fn settings(state: State<'_, Option<Repo>>) -> Result<Value, String> {
    let r = repo(&state)?;
    let pairs = env_pairs(&r.root);
    let get = |k: &str| pairs.iter().find(|(key, _)| key == k).map(|(_, v)| v.clone());
    let mut env = serde_json::Map::new();
    for k in ENV_SECRET {
        env.insert(k.into(), json!(get(k).is_some()));
    }
    for k in ENV_PLAIN {
        env.insert(k.into(), json!(get(k).unwrap_or_default()));
    }
    let s = secrets(&r.root);
    Ok(json!({
        "env": env,
        "client_secret": s.join("client_secret.json").is_file(),
        "youtube_token": s.join("youtube_token.json").is_file(),
        "cookies": py_json(r, &["src.cookies", "--status"]).unwrap_or_else(|e| json!({"present": false, "error": e})),
    }))
}

/// Ubah satu key di .env tanpa menyentuh baris lain. Nilai kosong = hapus key.
#[tauri::command]
fn set_env(state: State<'_, Option<Repo>>, key: String, value: String) -> Result<(), String> {
    let r = repo(&state)?;
    if !ENV_SECRET.contains(&key.as_str()) && !ENV_PLAIN.contains(&key.as_str()) {
        return Err("Key tidak dikenal".into());
    }
    let value = value.trim();
    if value.len() > 400 || value.chars().any(|c| c.is_control()) {
        return Err("Nilai tidak valid".into());
    }
    let path = r.root.join(".env");
    let text = fs::read_to_string(&path).unwrap_or_default();
    write_atomic(&path, edit_env(&text, &key, value).as_bytes())
}

/// Ganti/tambah/hapus satu KEY di teks .env. Komentar dan key lain tidak disentuh.
fn edit_env(text: &str, key: &str, value: &str) -> String {
    let mut lines: Vec<String> = vec![];
    let mut done = false;
    for line in text.lines() {
        let t = line.trim_start();
        let is_key = !t.starts_with('#') && t.split_once('=').is_some_and(|(k, _)| k.trim() == key);
        if is_key {
            if !done && !value.is_empty() {
                lines.push(format!("{key}={value}"));
            }
            done = true;
        } else {
            lines.push(line.to_string());
        }
    }
    if !done && !value.is_empty() {
        lines.push(format!("{key}={value}"));
    }
    lines.join("\n") + "\n"
}

#[cfg(test)]
mod tests {
    use super::edit_env;

    const BASE: &str = "# komentar\nANTHROPIC_API_KEY=\n# GEMINI_MODEL=x\nGEMINI_API_KEY=abc\n";

    #[test]
    fn replaces_only_the_key() {
        let out = edit_env(BASE, "GEMINI_API_KEY", "new");
        assert_eq!(out, "# komentar\nANTHROPIC_API_KEY=\n# GEMINI_MODEL=x\nGEMINI_API_KEY=new\n");
    }

    #[test]
    fn appends_missing_key_and_keeps_comments() {
        let out = edit_env(BASE, "GEMINI_MODEL", "gemini-3.5-flash");
        assert!(out.contains("# GEMINI_MODEL=x\n"));
        assert!(out.ends_with("GEMINI_MODEL=gemini-3.5-flash\n"));
    }

    #[test]
    fn empty_value_removes_key() {
        let out = edit_env(BASE, "GEMINI_API_KEY", "");
        assert!(!out.contains("GEMINI_API_KEY"));
        assert!(out.contains("# komentar"));
    }

    #[test]
    fn works_on_empty_file() {
        assert_eq!(edit_env("", "WHISPER_MODEL", "small"), "WHISPER_MODEL=small\n");
    }
}

/// client_secret.json harus OAuth client tipe "Desktop app" (kunci "installed").
#[tauri::command]
fn save_client_secret(state: State<'_, Option<Repo>>, content: String) -> Result<(), String> {
    let r = repo(&state)?;
    if content.len() > 64 * 1024 {
        return Err("File terlalu besar untuk client_secret.json".into());
    }
    let v: Value = serde_json::from_str(&content).map_err(|_| "Bukan file JSON".to_string())?;
    if v.get("web").is_some() {
        return Err("OAuth client ini tipe Web. Buat ulang dengan tipe Desktop app.".into());
    }
    let ok = v["installed"]["client_id"].is_string() && v["installed"]["client_secret"].is_string();
    if !ok {
        return Err("Bukan client_secret.json dari Google Cloud (tipe Desktop app).".into());
    }
    let s = secrets(&r.root);
    write_atomic(&s.join("client_secret.json"), content.as_bytes())?;
    let _ = fs::remove_file(s.join("youtube_token.json")); // token lama milik client lama
    Ok(())
}

/// Diperiksa src.cookies (format, ada cookie youtube.com, belum kedaluwarsa) baru disimpan.
#[tauri::command]
fn save_cookies(state: State<'_, Option<Repo>>, content: String) -> Result<Value, String> {
    let r = repo(&state)?;
    if content.len() > 1024 * 1024 {
        return Err("File terlalu besar (maksimal 1 MB).".into());
    }
    let tmp = secrets(&r.root).join("cookies.import.txt");
    write_atomic(&tmp, content.as_bytes())?;
    let res = py_json(r, &["src.cookies", &tmp.to_string_lossy()]);
    let _ = fs::remove_file(&tmp);
    res
}

#[tauri::command]
fn forget(state: State<'_, Option<Repo>>, what: String) -> Result<(), String> {
    let r = repo(&state)?;
    let file = match what.as_str() {
        "cookies" => "cookies.txt",
        "youtube_token" => "youtube_token.json",
        "client_secret" => "client_secret.json",
        _ => return Err("Tidak dikenal".into()),
    };
    match fs::remove_file(secrets(&r.root).join(file)) {
        Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(e.to_string()),
        _ => Ok(()),
    }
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
        "gpu": runs_ok("nvidia-smi", "-L"),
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
        .envs(env_pairs(&r.root)) // isi .env terbaru, jadi perubahan di Pengaturan langsung berlaku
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
    #[serde(default)]
    hook: bool,
    /// judul clip di bagian atas video
    #[serde(default = "yes")]
    title: bool,
    /// catatan konteks dari AI di awal clip
    #[serde(default = "yes")]
    note: bool,
    /// zoom punch di momen punchline
    #[serde(default = "yes")]
    zoom: bool,
    /// tampilan caption: font (family dari fonts/), warna sorot #RRGGBB, ukuran, animasi, huruf kapital
    #[serde(default)]
    font: Option<String>,
    #[serde(default)]
    cap_color: Option<String>,
    #[serde(default)]
    cap_size: Option<String>,
    #[serde(default = "yes")]
    cap_motion: bool,
    #[serde(default = "yes")]
    upper: bool,
    /// jeda yang disisakan di jump cut
    #[serde(default)]
    cut_pad: Option<String>,
    /// AI manual: fase 1 tulis prompt, fase 2 (answer terisi) pakai jawaban yang ditempel
    #[serde(default)]
    manual: bool,
    #[serde(default)]
    answer: Option<String>,
}

fn yes() -> bool {
    true
}

/// Nama font dari daftar `fonts`: huruf, angka, spasi, dan tanda hubung saja.
fn valid_font(name: &str) -> bool {
    !name.is_empty() && name.len() <= 64 && name.chars().all(|c| c.is_ascii_alphanumeric() || c == ' ' || c == '-')
}

fn valid_color(c: &str) -> bool {
    c.len() == 7 && c.starts_with('#') && c[1..].chars().all(|ch| ch.is_ascii_hexdigit())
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
    if let Some(l) = choice(opts.layout, &["auto", "auto-canvas", "auto-track", "canvas", "center", "track", "duo", "speaker"], "layout")? {
        args.extend(["--layout".into(), l]);
    }
    if let Some(c) = choice(opts.captions, &["karaoke", "pop", "standard", "sorot", "none"], "caption")? {
        args.extend(["--captions".into(), c]);
    }
    if opts.hook {
        args.push("--hook".into());
    }
    if !opts.title {
        args.push("--no-title".into());
    }
    if !opts.note {
        args.push("--no-note".into());
    }
    if !opts.zoom {
        args.push("--no-zoom".into());
    }
    if let Some(f) = opts.font.filter(|f| !f.is_empty()) {
        if !valid_font(&f) {
            return Err("Nama font tidak valid".into());
        }
        args.extend(["--font".into(), f]);
    }
    if let Some(c) = opts.cap_color.filter(|c| !c.is_empty()) {
        if !valid_color(&c) {
            return Err("Warna caption harus #RRGGBB".into());
        }
        args.extend(["--cap-color".into(), c]);
    }
    if let Some(s) = choice(opts.cap_size, &["kecil", "sedang", "besar"], "ukuran caption")? {
        args.extend(["--cap-size".into(), s]);
    }
    if !opts.cap_motion {
        args.push("--no-cap-motion".into());
    }
    if !opts.upper {
        args.push("--mixed-case".into());
    }
    if let Some(p) = choice(opts.cut_pad, &["rapat", "sedang", "longgar"], "jeda jump cut")? {
        args.extend(["--cut-pad".into(), p]);
    }
    if opts.manual || opts.answer.is_some() {
        args.push("--manual".into());
    }
    if let Some(answer) = opts.answer {
        if answer.trim().is_empty() || answer.len() > 2 * 1024 * 1024 {
            return Err("Tempel jawaban AI dulu".into());
        }
        let path = r.root.join("work").join("_manual_answer.txt");
        write_atomic(&path, answer.as_bytes())?;
        args.extend(["--answer".into(), path.to_string_lossy().into_owned()]);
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

/// out/<id>/summary.json atau transcript.json untuk tab Ringkasan/Transkrip. null kalau belum ada.
#[tauri::command]
fn project_doc(state: State<'_, Option<Repo>>, video_id: String, which: String) -> Result<Value, String> {
    let r = repo(&state)?;
    if !valid_id(&video_id) {
        return Err("ID video tidak valid".into());
    }
    let file = match which.as_str() {
        "summary" => "summary.json",
        "transcript" => "transcript.json",
        _ => return Err("Dokumen tidak dikenal".into()),
    };
    match fs::read_to_string(r.root.join("out").join(&video_id).join(file)) {
        Ok(text) => serde_json::from_str(&text).map_err(|e| e.to_string()),
        Err(_) => Ok(Value::Null),
    }
}

/// Baris caption, judul, dan gaya caption saat ini untuk editor clip.
#[tauri::command]
fn clip_lines(state: State<'_, Option<Repo>>, video_id: String, n: u32) -> Result<Value, String> {
    let r = repo(&state)?;
    if !valid_id(&video_id) {
        return Err("ID video tidak valid".into());
    }
    py_json(r, &["src.rerender", &video_id, &n.to_string(), "--lines"])
}

/// Render ulang satu clip dengan hasil edit (judul, gaya caption, baris caption).
#[tauri::command]
fn start_rerender(app: AppHandle, state: State<'_, Option<Repo>>, jobs: State<'_, Jobs>, video_id: String, n: u32,
                  edit: Value) -> Result<(), String> {
    let r = repo(&state)?;
    if !valid_id(&video_id) || n == 0 {
        return Err("Clip tidak valid".into());
    }
    if let Some(look) = edit.get("look") {
        let font_ok = look.get("font").and_then(Value::as_str).map_or(true, valid_font);
        let color_ok = look.get("color").and_then(Value::as_str).map_or(true, valid_color);
        if !font_ok || !color_ok {
            return Err("Tampilan caption tidak valid".into());
        }
    }
    if let Some(c) = edit.get("captions").and_then(Value::as_str) {
        if !["karaoke", "pop", "standard", "sorot", "none"].contains(&c) {
            return Err("Gaya caption tidak dikenal".into());
        }
    }
    let text = serde_json::to_string(&edit).map_err(|e| e.to_string())?;
    if text.len() > 512 * 1024 {
        return Err("Hasil edit terlalu besar".into());
    }
    let path = r.root.join("work").join("_edit.json");
    write_atomic(&path, text.as_bytes())?;
    let args = vec!["-m".into(), "src.rerender".into(), video_id.clone(), n.to_string(), "--edit".into(),
                    path.to_string_lossy().into_owned()];
    spawn_job(app, r, &jobs, "rerender", format!("edit {video_id} #{n}"), args)
}

fn idle(jobs: &Jobs) -> Result<(), String> {
    if jobs.0.lock().unwrap().is_some() {
        return Err("Tunggu job yang sedang jalan selesai dulu".into());
    }
    Ok(())
}

/// Hapus project: out/<id> (clip, ringkasan, prompt) dan, kalau `cache`, work/<id> (audio, transkrip, cache AI).
/// Clip yang sudah di-upload tetap ada di YouTube.
#[tauri::command]
fn delete_project(state: State<'_, Option<Repo>>, jobs: State<'_, Jobs>, video_id: String, cache: bool) -> Result<(), String> {
    let r = repo(&state)?;
    if !valid_id(&video_id) {
        return Err("ID video tidak valid".into());
    }
    idle(&jobs)?;
    let mut dirs = vec![r.root.join("out").join(&video_id)];
    if cache {
        dirs.push(r.root.join("work").join(&video_id));
    }
    for d in dirs {
        if let Err(e) = fs::remove_dir_all(&d) {
            if e.kind() != std::io::ErrorKind::NotFound {
                return Err(format!("Gagal menghapus {}: {e}. Tutup file atau folder yang masih terbuka lalu coba lagi.", d.display()));
            }
        }
    }
    Ok(())
}

/// Hapus satu clip (file mp4 + entrinya di clips.json). Nomor clip lain ikut bergeser.
#[tauri::command]
fn delete_clip(state: State<'_, Option<Repo>>, jobs: State<'_, Jobs>, video_id: String, n: u32) -> Result<Value, String> {
    let r = repo(&state)?;
    if !valid_id(&video_id) || n == 0 {
        return Err("Clip tidak valid".into());
    }
    idle(&jobs)?;
    let res = py_json(r, &["src.rerender", &video_id, &n.to_string(), "--delete"])?;
    match res.get("error").and_then(Value::as_str) {
        Some(e) => Err(e.to_string()),
        None => Ok(res),
    }
}

/// Font caption yang tersedia di folder fonts/ (nama family untuk libass).
#[tauri::command]
fn fonts(state: State<'_, Option<Repo>>) -> Result<Value, String> {
    py_json(repo(&state)?, &["src.captions", "--fonts"])
}

/// Prompt AI manual (out/<id>/manual_prompt.txt) untuk disalin ke ChatGPT/Gemini.
#[tauri::command]
fn manual_prompt(state: State<'_, Option<Repo>>, video_id: String) -> Result<String, String> {
    let r = repo(&state)?;
    if !valid_id(&video_id) {
        return Err("ID video tidak valid".into());
    }
    fs::read_to_string(r.root.join("out").join(&video_id).join("manual_prompt.txt"))
        .map_err(|_| "Prompt belum dibuat".into())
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
                // font caption, untuk preview tampilan teks di aplikasi
                let _ = app.asset_protocol_scope().allow_directory(r.root.join("fonts"), false);
            }
            Ok(())
        })
        .manage(repo)
        .manage(Jobs::default())
        .invoke_handler(tauri::generate_handler![
            status, start_pipeline, start_upload, cancel, projects, open,
            settings, set_env, save_client_secret, save_cookies, forget, project_doc, manual_prompt,
            clip_lines, start_rerender, fonts, delete_project, delete_clip
        ])
        .run(tauri::generate_context!())
        .expect("gagal menjalankan KlipYerOnline");
}
