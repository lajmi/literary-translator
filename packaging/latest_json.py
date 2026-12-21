"""Write the updater manifest (latest.json) for a release, from the signed bundles.

    python3 packaging/latest_json.py <folder> <tag> <download base URL> > latest.json

<folder> holds the release assets: the NSIS installer (*-setup.exe) and the AppImage,
each with its .sig file (written by `tauri build` with createUpdaterArtifacts). The
app's updater (tauri-plugin-updater) reads this file and accepts a download only if
its signature matches the public key built into the app. Stdlib only.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

PLATFORMS = {
    "windows-x86_64": "*-setup.exe",
    "linux-x86_64": "*.AppImage",
}


def manifest(folder: Path, tag: str, base_url: str) -> dict:
    platforms = {}
    for platform, pattern in PLATFORMS.items():
        files = sorted(folder.glob(pattern))
        if len(files) != 1:
            raise SystemExit(f"expected one {pattern} in {folder}, found {len(files)}")
        bundle = files[0]
        sig = bundle.with_name(bundle.name + ".sig")
        if not sig.is_file():
            raise SystemExit(f"{sig.name} is missing: was the build signed?")
        platforms[platform] = {
            "signature": sig.read_text(encoding="utf-8").strip(),
            "url": f"{base_url.rstrip('/')}/{bundle.name}",
        }
    return {
        "version": tag.removeprefix("v"),
        "notes": f"مترجم أدبي {tag}",
        "pub_date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": platforms,
    }


if __name__ == "__main__":
    folder, tag, base = sys.argv[1:4]
    print(json.dumps(manifest(Path(folder), tag, base), ensure_ascii=False, indent=2))
