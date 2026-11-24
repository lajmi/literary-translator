//! Stand-in for the engine in `tests/lifecycle.rs`; its argument chooses how it behaves.

use std::io::{Read, Write};
use std::net::TcpListener;
use std::thread;
use std::time::Duration;

fn main() {
    let mode = std::env::args().nth(1).unwrap_or_default();
    if mode == "silent" {
        thread::sleep(Duration::from_secs(60));
    }
    println!(r#"{{"event":"starting","version":"9.9.9","log_dir":"logs"}}"#);
    if mode == "crash" {
        eprintln!("error: the library is broken");
        std::process::exit(1);
    }
    let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
    println!("a line that is not JSON");
    println!(
        r#"{{"event":"listening","port":{}}}"#,
        listener.local_addr().unwrap().port()
    );
    if mode == "deaf" {
        thread::sleep(Duration::from_secs(60)); // listens but never answers
    }
    thread::spawn(move || {
        let mut answered = 0;
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { continue };
            let _ = stream.read(&mut [0u8; 512]);
            answered += 1;
            // "slow": not ready for the first requests
            let status = if mode == "slow" && answered < 4 {
                "503 Busy"
            } else {
                "200 OK"
            };
            let _ = write!(stream, "HTTP/1.1 {status}\r\nContent-Length: 2\r\n\r\n{{}}");
        }
    });
    let mut sink = Vec::new();
    let _ = std::io::stdin().read_to_end(&mut sink); // ends when the app closes our stdin
    if std::env::args().nth(1).as_deref() == Some("stubborn") {
        thread::sleep(Duration::from_secs(60));
    }
}
