# PyInstaller spec of the engine sidecar (one-folder build → engine/dist/lt-engine/).
# Run from engine/:  uv run --group package pyinstaller --noconfirm packaging/lt-engine.spec
# ruff: noqa
import json
from pathlib import Path

ENGINE = Path(SPECPATH).parent
package_json = ENGINE.parent / "app" / "package.json"
version = json.loads(package_json.read_text(encoding="utf-8"))["version"]
build = ENGINE / "build"
build.mkdir(exist_ok=True)
version_file = build / "VERSION"
version_file.write_text(version + "\n", encoding="utf-8")

a = Analysis(
    [str(ENGINE / "packaging" / "entry.py")],
    pathex=[str(ENGINE / "src")],
    datas=[
        (str(version_file), "."),
        (str(ENGINE / "seeds"), "seeds"),
        (str(ENGINE / "src" / "engine" / "export" / "fonts"), "engine/export/fonts"),
    ],
    # uvicorn picks its loop/protocol implementations by name at run time
    hiddenimports=[
        "uvicorn.lifespan.on",
        "uvicorn.loops.auto",
        "uvicorn.loops.asyncio",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets.auto",
    ],
    excludes=["tkinter", "pytest", "ruff", "PIL", "numpy"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    exclude_binaries=True,
    name="lt-engine",
    # A console program: a windowed one has no stdin/stdout on Windows, and the app
    # talks to it through them. The app starts it without a console window.
    console=True,
    upx=False,
)
COLLECT(exe, a.binaries, a.datas, name="lt-engine", upx=False)
