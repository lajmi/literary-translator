"""REST endpoints for the packaged app (Phase 7), registered by ``api.create_app``:
models, settings, backups, data folder, first run, about.

    GET    /ollama                      running?, installed / needed / loaded models
    POST   /ollama/pulls                {"model"}: start (or resume) a download
    GET    /ollama/pulls                progress of the downloads
    DELETE /ollama/pulls?model=         cancel, or clear a finished one
    DELETE /ollama/models?model=        delete an installed model
    GET    /ollama/install              installing Ollama itself (Windows): progress
    POST   /ollama/install              start (or resume) it; DELETE: cancel or clear
    PATCH  /settings                    {"model"?, "vision_model"?, "embed_model"?}
    GET    /data                        folder, sizes, backups
    POST   /backups                     back up now
    POST   /backups/restore             {"name"} (a listed backup) or {"path"} (.db / .zip)
    POST   /data/export                 {"path"}: zip of everything
    PUT    /data/folder                 {"path"}: use (or copy the library to) a folder
    GET    /setup, POST /setup/complete first-run wizard
    GET    /about                       version, folders
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from engine import __version__, backup, db, ollama_admin
from engine.config import LiveSettings, SettingsError, default_db_path, save_settings, settings_path
from engine.jobs import Jobs
from engine.logs import log_dir
from engine.memory.csvio import CsvImportError
from engine.memory.seeds import load_seeds
from engine.ollama_admin import PullManager
from engine.ollama_install import OllamaInstaller, supported
from engine.translator.ollama_client import OllamaClient, OllamaError, is_remote_model
from engine.version import seeds_dir


class ModelIn(BaseModel):
    model: str = Field(min_length=1)


class SettingsIn(BaseModel):
    model: str | None = Field(None, min_length=1)
    vision_model: str | None = Field(None, min_length=1)
    embed_model: str | None = Field(None, min_length=1)


class RestoreIn(BaseModel):
    name: str | None = None
    path: str | None = None


class PathIn(BaseModel):
    path: str


def _absolute(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise HTTPException(422, "path must be absolute")
    return path


def _refuse_remote(model: str) -> None:
    if is_remote_model(model):
        raise HTTPException(422, f"{model} runs on a remote server; only local models are allowed")


def register_system_routes(
    app: FastAPI,
    settings: LiveSettings,
    ollama: Callable[[], OllamaClient],
    pulls: PullManager,
    jobs: Jobs,
    installer: OllamaInstaller,
) -> None:
    def idle_or_409() -> None:
        if jobs.running:
            raise HTTPException(409, f"busy: {', '.join(jobs.running)}; wait until it finishes")

    def save(**changes) -> None:
        try:
            save_settings(changes)
        except (SettingsError, OSError) as exc:
            raise HTTPException(500, f"cannot save the settings: {exc}") from exc

    # --- models ---

    @app.get("/ollama")
    async def ollama_status() -> dict:
        return await ollama_admin.status(ollama(), settings)

    @app.post("/ollama/pulls", status_code=202)
    async def start_pull(data: ModelIn) -> dict:
        _refuse_remote(data.model)
        return pulls.start(data.model.strip()).to_dict()

    @app.get("/ollama/pulls")
    async def list_pulls() -> list[dict]:
        return [p.to_dict() for p in pulls.list()]

    @app.delete("/ollama/pulls", status_code=204)
    async def cancel_pull(model: str) -> None:
        await pulls.cancel(model)

    @app.delete("/ollama/models", status_code=204)
    async def delete_model(model: str) -> None:
        try:
            await ollama_admin.delete_model(ollama(), model)
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from exc
        except OllamaError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/ollama/install")
    async def install_status() -> dict:
        return installer.progress.to_dict()

    @app.post("/ollama/install", status_code=202)
    async def install_ollama() -> dict:
        if not supported():
            raise HTTPException(422, "installing Ollama from the app is only available on Windows")
        if not installer.progress.active:
            try:
                await ollama().list_tags()
            except (OllamaError, httpx.HTTPError):
                pass
            else:
                raise HTTPException(409, "Ollama is already installed and running")
        return installer.start().to_dict()

    @app.delete("/ollama/install", status_code=204)
    async def cancel_install() -> None:
        if not await installer.cancel():
            raise HTTPException(409, "Ollama's installer is running and can't be stopped")

    @app.patch("/settings")
    async def change_settings(data: SettingsIn) -> dict:
        changes = {k: v.strip() for k, v in data.model_dump().items() if v is not None}
        try:
            tags = {t["name"]: t for t in await ollama().list_tags()}
        except OllamaError:
            tags = {}
        for model in changes.values():
            _refuse_remote(model)
            if is_remote_model(model, tags.get(model)):
                raise HTTPException(422, f"{model} runs on a remote server")
        if changes:
            save(**changes)
            settings.update(**changes)
        return {k: getattr(settings, k) for k in ("model", "vision_model", "embed_model")}

    # --- data ---

    @app.get("/data")
    def data_info() -> dict:
        path = settings.resolved_db_path
        return {
            "folder": str(path.parent),
            "default_folder": str(default_db_path().parent),
            "db_path": str(path),
            "size": path.stat().st_size if path.is_file() else 0,
            "backups_folder": str(backup.backups_dir(path)),
            "keep_daily": backup.KEEP_DAILY,
            "backups": [asdict(b) | {"path": str(b.path)} for b in backup.list_backups(path)],
        }

    @app.post("/backups", status_code=201)
    def back_up_now() -> dict:
        try:
            made = backup.create(settings.resolved_db_path)
        except (backup.BackupError, OSError) as exc:
            raise HTTPException(500, str(exc)) from exc
        return asdict(made) | {"path": str(made.path)}

    @app.post("/backups/restore")
    async def restore(data: RestoreIn) -> dict:
        # async on purpose: runs on the event loop, so no other request can start a
        # translation between the busy check and the replacement
        idle_or_409()
        path = settings.resolved_db_path
        if data.name:
            found = next((b for b in backup.list_backups(path) if b.name == data.name), None)
            if found is None:
                raise HTTPException(404, f"backup {data.name} not found")
            source = found.path
        elif data.path:
            source = _absolute(data.path)
        else:
            raise HTTPException(422, "give name or path")
        try:
            previous = backup.restore(path, source)
        except (backup.BackupError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"restored": source.name, "previous": previous.name if previous else None}

    @app.post("/data/export")
    def export_data(data: PathIn) -> dict:
        path = _absolute(data.path)
        if path.suffix.lower() != ".zip":
            path = path.with_name(path.name + ".zip")
        if not path.parent.is_dir():
            raise HTTPException(422, f"folder not found: {path.parent}")
        try:
            return backup.export_all(settings.resolved_db_path, path)
        except (backup.BackupError, OSError) as exc:
            raise HTTPException(500, str(exc)) from exc

    @app.put("/data/folder")
    async def change_folder(data: PathIn) -> dict:
        idle_or_409()
        folder = _absolute(data.path)
        try:
            target, what = backup.use_folder(settings.resolved_db_path, folder)
            db.connect(target).close()  # create or migrate it now, so errors show here
        except (backup.BackupError, db.DatabaseTooNewError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
        save(db_path=str(target))
        settings.update(db_path=target)
        return {"folder": str(folder), "result": what}

    # --- first run and about ---

    @app.get("/setup")
    def setup() -> dict:
        with closing(db.connect(settings.resolved_db_path)) as conn:
            projects = len(db.list_projects(conn))
        return {
            "needed": not settings.setup_done and projects == 0,
            "done": settings.setup_done,
            "projects": projects,
        }

    @app.post("/setup/seed")
    def seed() -> dict:
        """Global style rules and phrasebook, if that scope is still empty."""
        with closing(db.connect(settings.resolved_db_path)) as conn:
            try:
                results = load_seeds(conn, seeds_dir())
            except CsvImportError as exc:
                raise HTTPException(500, str(exc)) from exc
        return {r.kind: r.result.added if r.result else 0 for r in results}

    @app.post("/setup/complete")
    def complete_setup() -> dict:
        save(setup_done=True)
        settings.update(setup_done=True)
        return {"done": True}

    @app.get("/about")
    def about() -> dict:
        return {
            "version": __version__,
            "log_dir": str(log_dir()),
            "settings_path": str(settings_path()),
            "data_folder": str(settings.resolved_db_path.parent),
        }
