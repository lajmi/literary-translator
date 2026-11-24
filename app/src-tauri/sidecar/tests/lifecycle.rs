//! Start, stop and failure of a child engine, with real processes.
//! With `LT_ENGINE_BIN` set, the real frozen engine is tested too.

use std::process::Command;
use std::time::{Duration, Instant};

use lt_sidecar::{Engine, http_status};

fn fake(mode: &str) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_fake-engine"));
    command.arg(mode);
    command
}

const WAIT: Duration = Duration::from_secs(20);

#[test]
fn starts_answers_and_stops() {
    let mut engine = Engine::start(fake("ok"), WAIT).unwrap();
    assert_eq!(engine.version, "9.9.9");
    assert_eq!(engine.log_dir.to_str(), Some("logs"));
    assert_eq!(engine.url(), format!("http://127.0.0.1:{}", engine.port));
    assert!(engine.is_running());
    let port = engine.port;
    assert!(engine.stop(WAIT), "should end by itself when stdin closes");
    assert!(!engine.is_running());
    assert_eq!(http_status(port, "/health"), None);
}

#[test]
fn waits_until_the_engine_is_ready() {
    let engine = Engine::start(fake("slow"), WAIT).unwrap();
    assert_eq!(
        http_status(engine.port, "/health?engine_only=true"),
        Some(200)
    );
}

#[test]
fn each_engine_has_its_own_port() {
    let a = Engine::start(fake("ok"), WAIT).unwrap();
    let b = Engine::start(fake("ok"), WAIT).unwrap();
    assert_ne!(a.port, b.port);
}

#[test]
fn a_stubborn_engine_is_killed() {
    let mut engine = Engine::start(fake("stubborn"), WAIT).unwrap();
    assert!(!engine.stop(Duration::from_millis(300)));
    assert!(!engine.is_running());
}

#[test]
fn dropping_the_engine_stops_it() {
    let engine = Engine::start(fake("ok"), WAIT).unwrap();
    let port = engine.port;
    drop(engine);
    assert_eq!(http_status(port, "/health"), None);
}

#[test]
fn a_crash_is_reported_with_its_reason() {
    let error = Engine::start(fake("crash"), WAIT).unwrap_err();
    assert!(
        error.message.contains("stopped while starting"),
        "{}",
        error.message
    );
    assert!(
        error.message.contains("the library is broken"),
        "{}",
        error.message
    );
    assert_eq!(error.log_dir.unwrap().to_str(), Some("logs"));
}

#[test]
fn silence_times_out() {
    for mode in ["silent", "deaf"] {
        let begun = Instant::now();
        let error = Engine::start(fake(mode), Duration::from_millis(700)).unwrap_err();
        assert!(
            error.message.contains("in time"),
            "{mode}: {}",
            error.message
        );
        assert!(begun.elapsed() < Duration::from_secs(10));
    }
}

#[test]
fn a_missing_program_is_reported() {
    let error = Engine::start(Command::new("no-such-engine-here"), WAIT).unwrap_err();
    assert!(error.message.contains("cannot start no-such-engine-here"));
}

#[test]
fn the_real_engine() {
    let Some(program) = std::env::var_os("LT_ENGINE_BIN") else {
        return;
    };
    let folder = std::env::temp_dir().join(format!("lt-sidecar-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    let mut command = Command::new(program);
    command
        .arg("--db")
        .arg(folder.join("library.db"))
        .args(["serve", "--sidecar", "--port", "0"]);
    command
        .env("LT_SETTINGS", folder.join("settings.json"))
        .env("XDG_STATE_HOME", folder.join("state"));
    let mut engine = Engine::start(command, Duration::from_secs(60)).unwrap();
    assert!(folder.join("library.db").is_file());
    assert!(engine.stop(Duration::from_secs(10)), "should end by itself");
    std::fs::remove_dir_all(folder).unwrap();
}
