//! Self-update (tauri-plugin-updater). Only when the user clicks "check for updates":
//! the app never contacts the update server on its own.

use crate::engine::Sidecar;

/// Whether this installation can replace itself, else why not (shown in Settings).
/// Windows (NSIS) and the Linux AppImage can; a .deb install is updated by
/// installing the new .deb, and a development build not at all.
#[tauri::command]
pub fn update_support() -> Result<(), String> {
    if cfg!(debug_assertions) {
        return Err("dev".into());
    }
    if cfg!(target_os = "linux") && std::env::var_os("APPIMAGE").is_none() {
        return Err("deb".into());
    }
    Ok(())
}

/// Stop the engine before the installer replaces the app's files (on Windows a
/// running lt-engine.exe would be locked). The app restarts afterwards.
#[tauri::command]
pub fn stop_engine_for_update(sidecar: tauri::State<Sidecar>) {
    sidecar.close();
}
