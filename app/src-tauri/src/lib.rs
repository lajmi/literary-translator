mod engine;

use engine::Sidecar;
use tauri::{Manager, RunEvent};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .manage(Sidecar::new())
        .invoke_handler(tauri::generate_handler![
            engine::engine_status,
            engine::restart_engine,
            engine::open_logs_folder
        ])
        .setup(|app| {
            Sidecar::launch(app.handle());
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the application")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                app.state::<Sidecar>().close();
            }
        });
}
