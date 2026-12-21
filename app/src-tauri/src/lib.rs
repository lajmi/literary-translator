mod engine;
mod update;

use engine::Sidecar;
use tauri::{Manager, RunEvent};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        .manage(Sidecar::new())
        .invoke_handler(tauri::generate_handler![
            engine::engine_status,
            engine::restart_engine,
            engine::open_logs_folder,
            update::update_support,
            update::stop_engine_for_update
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
