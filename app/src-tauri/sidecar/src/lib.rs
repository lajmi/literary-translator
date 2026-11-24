//! The engine as a child process of the app. The contract is documented in
//! `engine/src/engine/serve.py`:
//!
//! - it prints JSON lines on stdout: `starting` (with its log folder), then
//!   `listening` with the free port it bound itself;
//! - it is ready once `GET /health?engine_only=true` answers 200;
//! - it exits when its stdin closes, which also happens if the app crashes or is
//!   killed, so it can never be left running alone.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant};

const STDERR_KEPT: usize = 4000;

/// A line of the handshake.
#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    Starting { version: String, log_dir: PathBuf },
    Listening { port: u16 },
}

/// Parse one stdout line; anything that isn't a handshake line is ignored.
pub fn parse_event(line: &str) -> Option<Event> {
    let value: serde_json::Value = serde_json::from_str(line.trim()).ok()?;
    match value.get("event")?.as_str()? {
        "starting" => Some(Event::Starting {
            version: value.get("version")?.as_str()?.to_owned(),
            log_dir: PathBuf::from(value.get("log_dir")?.as_str()?),
        }),
        "listening" => {
            let port = u16::try_from(value.get("port")?.as_u64()?).ok()?;
            (port != 0).then_some(Event::Listening { port })
        }
        _ => None,
    }
}

/// Status code of `GET path` on a local port (plain HTTP, short timeouts).
pub fn http_status(port: u16, path: &str) -> Option<u16> {
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_millis(500)).ok()?;
    stream.set_read_timeout(Some(Duration::from_secs(2))).ok()?;
    stream
        .set_write_timeout(Some(Duration::from_secs(2)))
        .ok()?;
    let request =
        format!("GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    stream.write_all(request.as_bytes()).ok()?;
    let mut line = String::new();
    BufReader::new(stream).read_line(&mut line).ok()?;
    line.split_whitespace().nth(1)?.parse().ok()
}

/// A running, ready engine. Dropping it stops it.
#[derive(Debug)]
pub struct Engine {
    child: Child,
    stdin: Option<ChildStdin>,
    stderr: Arc<Mutex<String>>,
    pub port: u16,
    pub version: String,
    pub log_dir: PathBuf,
}

/// Why the engine did not start; `log_dir` is known if it got that far.
#[derive(Debug, Clone)]
pub struct StartError {
    pub message: String,
    pub log_dir: Option<PathBuf>,
}

impl Engine {
    /// Start `command` and wait until the engine answers, at most `timeout`.
    pub fn start(mut command: Command, timeout: Duration) -> Result<Engine, StartError> {
        let deadline = Instant::now() + timeout;
        command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            command.creation_flags(CREATE_NO_WINDOW);
        }
        let mut child = command.spawn().map_err(|e| StartError {
            message: format!(
                "cannot start {}: {e}",
                command.get_program().to_string_lossy()
            ),
            log_dir: None,
        })?;
        let stdin = child.stdin.take();
        let stdout = child.stdout.take().expect("stdout is piped");
        let stderr_pipe = child.stderr.take().expect("stderr is piped");

        let stderr = Arc::new(Mutex::new(String::new()));
        let tail = Arc::clone(&stderr);
        let stderr_reader = thread::spawn(move || keep_tail(stderr_pipe, &tail));
        let (send, events) = mpsc::channel();
        thread::spawn(move || {
            // keeps reading after the handshake, so the engine never blocks on stdout
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if let Some(event) = parse_event(&line) {
                    let _ = send.send(event);
                }
            }
        });

        let mut engine = Engine {
            child,
            stdin,
            stderr,
            port: 0,
            version: String::new(),
            log_dir: PathBuf::new(),
        };
        let outcome = engine.wait_ready(&events, deadline);
        if let Err(reason) = outcome {
            engine.kill();
            let _ = stderr_reader.join(); // its last words
            let words = engine.stderr_tail();
            let message = if words.is_empty() {
                reason
            } else {
                format!("{reason}\n{words}")
            };
            let log_dir = Some(engine.log_dir.clone()).filter(|p| !p.as_os_str().is_empty());
            return Err(StartError { message, log_dir });
        }
        Ok(engine)
    }

    fn wait_ready(
        &mut self,
        events: &mpsc::Receiver<Event>,
        deadline: Instant,
    ) -> Result<(), String> {
        while self.port == 0 {
            let left = deadline.saturating_duration_since(Instant::now());
            match events.recv_timeout(left) {
                Ok(Event::Starting { version, log_dir }) => {
                    self.version = version;
                    self.log_dir = log_dir;
                }
                Ok(Event::Listening { port }) => self.port = port,
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    return Err("the engine did not answer in time".into());
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    return Err("the engine stopped while starting".into());
                }
            }
        }
        loop {
            if http_status(self.port, "/health?engine_only=true") == Some(200) {
                return Ok(());
            }
            if !self.is_running() {
                return Err("the engine stopped while starting".into());
            }
            if Instant::now() >= deadline {
                return Err("the engine did not answer in time".into());
            }
            thread::sleep(Duration::from_millis(25));
        }
    }

    pub fn url(&self) -> String {
        format!("http://127.0.0.1:{}", self.port)
    }

    pub fn pid(&self) -> u32 {
        self.child.id()
    }

    pub fn is_running(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    /// The last things the engine wrote on stderr.
    pub fn stderr_tail(&self) -> String {
        self.stderr
            .lock()
            .map(|s| s.trim().to_owned())
            .unwrap_or_default()
    }

    /// Close stdin and let it finish; kill it after `grace`. True if it ended by itself.
    pub fn stop(&mut self, grace: Duration) -> bool {
        drop(self.stdin.take());
        let deadline = Instant::now() + grace;
        while Instant::now() < deadline {
            if !self.is_running() {
                return true;
            }
            thread::sleep(Duration::from_millis(20));
        }
        self.kill();
        false
    }

    fn kill(&mut self) {
        drop(self.stdin.take());
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        if self.is_running() {
            self.stop(Duration::from_secs(5));
        }
    }
}

fn keep_tail(mut pipe: impl Read, tail: &Mutex<String>) {
    let mut buffer = [0u8; 1024];
    while let Ok(n) = pipe.read(&mut buffer) {
        if n == 0 {
            break;
        }
        if let Ok(mut text) = tail.lock() {
            text.push_str(&String::from_utf8_lossy(&buffer[..n]));
            if text.len() > STDERR_KEPT {
                let mut cut = text.len() - STDERR_KEPT;
                while !text.is_char_boundary(cut) {
                    cut += 1;
                }
                text.drain(..cut);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn handshake_lines() {
        assert_eq!(
            parse_event(r#"{"event": "starting", "version": "0.7.0", "log_dir": "/l", "pid": 4}"#),
            Some(Event::Starting {
                version: "0.7.0".into(),
                log_dir: "/l".into()
            })
        );
        assert_eq!(
            parse_event("{\"event\":\"listening\",\"port\":51234}\r\n"),
            Some(Event::Listening { port: 51234 })
        );
        for bad in [
            "",
            "INFO: hello",
            "[1]",
            r#"{"event":"listening"}"#,
            r#"{"event":"listening","port":0}"#,
            r#"{"event":"listening","port":70000}"#,
            r#"{"event":"listening","port":"80"}"#,
            r#"{"event":"other","port":80}"#,
        ] {
            assert_eq!(parse_event(bad), None, "{bad}");
        }
    }

    #[test]
    fn stderr_tail_is_bounded_and_keeps_whole_characters() {
        let tail = Mutex::new(String::new());
        keep_tail("ش".repeat(5000).as_bytes(), &tail);
        let text = tail.lock().unwrap();
        assert!(text.len() <= STDERR_KEPT + 3 && text.ends_with('ش'));
    }
}
