//! The engine's place in the app: started when the app opens, stopped when it closes.
//!
//! - Packaged app: the frozen engine is bundled as a resource folder (`engine/`). It is
//!   a one-folder build, so it can't be a single-file `externalBin`.
//! - `tauri dev`: the program in `LT_ENGINE_BIN`; by default the engine of this
//!   checkout (`engine/.venv`, made by `uv sync`), started and stopped like the packaged
//!   one. `LT_ENGINE_BIN=external` (or no `.venv`): the engine you run yourself
//!   (`uv run engine serve`, port 8765).

use std::path::PathBuf;
use std::process::Command;
use std::sync::Mutex;
use std::time::Duration;

use lt_sidecar::Engine;
use serde::Serialize;
use tauri::path::BaseDirectory;
use tauri::{AppHandle, Manager};
use tauri_plugin_opener::OpenerExt;

const START_TIMEOUT: Duration = Duration::from_secs(90); // a first start can be scanned by antivirus
const STOP_GRACE: Duration = Duration::from_secs(6);
const DEV_URL: &str = "http://127.0.0.1:8765";

enum State {
    Starting,
    Running(Engine),
    Failed(String),
    /// Development: somebody else runs the engine.
    External,
    /// The app is closing.
    Closed,
}

pub struct Sidecar {
    state: Mutex<State>,
    log_dir: Mutex<Option<PathBuf>>,
}

/// What the interface needs to know (`engine_status`).
#[derive(Serialize)]
pub struct Status {
    state: &'static str, // starting | ready | failed
    url: Option<String>,
    message: Option<String>,
    /// The app started the engine itself, so it can restart it.
    managed: bool,
}

/// The engine of this checkout: `engine/.venv`'s console script (editable install, so
/// it runs the current sources).
fn dev_engine() -> Option<PathBuf> {
    let venv = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../engine/.venv");
    let script = if cfg!(windows) {
        venv.join("Scripts/engine.exe")
    } else {
        venv.join("bin/engine")
    };
    script.is_file().then_some(script)
}

fn program(app: &AppHandle) -> Option<PathBuf> {
    if cfg!(debug_assertions) {
        return match std::env::var_os("LT_ENGINE_BIN") {
            Some(value) if value == "external" => None,
            Some(value) => Some(PathBuf::from(value)),
            None => dev_engine(),
        };
    }
    let name = if cfg!(windows) {
        "engine/lt-engine.exe"
    } else {
        "engine/lt-engine"
    };
    app.path().resolve(name, BaseDirectory::Resource).ok()
}

impl Sidecar {
    pub fn new() -> Self {
        Sidecar {
            state: Mutex::new(State::Starting),
            log_dir: Mutex::new(None),
        }
    }

    /// Start the engine in the background; `engine_status` tells when it is ready.
    pub fn launch(app: &AppHandle) {
        let app = app.clone();
        std::thread::spawn(move || {
            let sidecar = app.state::<Sidecar>();
            let Some(program) = program(&app) else {
                *sidecar.state.lock().unwrap() = State::External;
                return;
            };
            let mut command = Command::new(program);
            command.args(["serve", "--sidecar", "--port", "0"]);
            let next = match Engine::start(command, START_TIMEOUT) {
                Ok(engine) => {
                    *sidecar.log_dir.lock().unwrap() = Some(engine.log_dir.clone());
                    State::Running(engine)
                }
                Err(error) => {
                    if error.log_dir.is_some() {
                        *sidecar.log_dir.lock().unwrap() = error.log_dir;
                    }
                    State::Failed(error.message)
                }
            };
            let mut state = sidecar.state.lock().unwrap();
            if !matches!(*state, State::Closed) {
                *state = next;
            } // else: the window was closed meanwhile; dropping `next` stops the engine
        });
    }

    /// Called when the app exits: no engine may stay behind.
    pub fn close(&self) {
        let last = std::mem::replace(&mut *self.state.lock().unwrap(), State::Closed);
        if let State::Running(mut engine) = last {
            engine.stop(STOP_GRACE);
        }
    }

    fn status(&self) -> Status {
        let mut state = self.state.lock().unwrap();
        if let State::Running(engine) = &mut *state
            && !engine.is_running()
        {
            let words = engine.stderr_tail();
            *state = State::Failed(if words.is_empty() {
                "the engine stopped".into()
            } else {
                words
            });
        }
        let status = |state, url, message, managed| Status {
            state,
            url,
            message,
            managed,
        };
        match &*state {
            State::Starting | State::Closed => status("starting", None, None, true),
            State::Running(engine) => status("ready", Some(engine.url()), None, true),
            State::Failed(message) => status("failed", None, Some(message.clone()), true),
            State::External => status("ready", Some(DEV_URL.into()), None, false),
        }
    }
}

#[tauri::command]
pub fn engine_status(sidecar: tauri::State<Sidecar>) -> Status {
    sidecar.status()
}

/// Start the engine again after it failed or stopped.
#[tauri::command]
pub fn restart_engine(app: AppHandle, sidecar: tauri::State<Sidecar>) {
    let mut state = sidecar.state.lock().unwrap();
    if matches!(*state, State::Failed(_)) {
        *state = State::Starting;
        drop(state);
        Sidecar::launch(&app);
    }
}

/// Open the engine's log folder in the file manager.
#[tauri::command]
pub fn open_logs_folder(app: AppHandle, sidecar: tauri::State<Sidecar>) -> Result<(), String> {
    let folder = sidecar
        .log_dir
        .lock()
        .unwrap()
        .clone()
        .ok_or("no logs yet")?;
    app.opener()
        .open_path(folder.to_string_lossy(), None::<&str>)
        .map_err(|e| e.to_string())
}
