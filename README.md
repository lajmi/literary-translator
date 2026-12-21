# مترجم أدبي · Literary Translator

Translates English novels into literary Arabic **on your own computer**, with a local
model run by [Ollama](https://ollama.com). Your text never leaves the machine.

## Install

Download the installer for your system from the Releases page.

| System | File | Notes |
|---|---|---|
| Windows 10/11 | `Literary Translator_<version>_x64-setup.exe` | per user, no administrator rights |
| Ubuntu/Debian | `Literary Translator_<version>_amd64.deb` | `sudo apt install ./<file>` |
| Other Linux | `Literary Translator_<version>_amd64.AppImage` | make it executable, then open it |

The first start opens a short wizard: data folder → Ollama → models (about 9 GB, once) →
your first novel → its first chapter.

On Windows, if Ollama is missing, the wizard offers to install it (about 2 GB): it
downloads Ollama's official installer from Ollama's GitHub releases, checks its checksum
and its signature ("Ollama Inc."), and runs it. No administrator rights are needed, and
nothing from your novels is sent. On Linux, install Ollama from ollama.com (it needs
`sudo`), then click "check again".

**Recommended:** 16 GB of memory for the best model, 8 GB for the lighter one (`gemma3:4b`).
A graphics card makes translation much faster.

### Windows: "Windows protected your PC"

The installer isn't code-signed yet, so Microsoft Defender SmartScreen warns about an
"unknown publisher". This does not mean a virus was found; it means Windows doesn't know
the file.

1. Make sure you downloaded it from this project's Releases page. To check the file, open
   PowerShell in the download folder, run `Get-FileHash .\<file>` and compare the result
   with `SHA256SUMS.txt` in the release.
2. In the blue window choose **More info**, then **Run anyway**.

If your antivirus quarantines `lt-engine.exe` (a false alarm some antivirus programs raise for
programs frozen with PyInstaller), restore it from quarantine and report it.

### التثبيت على Windows

عند تشغيل ملف التثبيت قد تظهر نافذة زرقاء: «قام Windows بحماية الكمبيوتر الخاص بك»، لأن
الملف غير موقّع رقميًا بعد. تأكّد أنك نزّلته من صفحة Releases هذه، ثم اضغط **مزيد من
المعلومات** ثم **التشغيل على أي حال**. بعد ذلك يقودك التطبيق خطوة خطوة.

## Your data

- Settings → «البيانات والنسخ الاحتياطي»: a backup is made every day (the last 7 are kept)
  and before every upgrade of the library. "Back up now", "Restore" and "Export all
  data" are there.
- **Moving to another computer:** "Export all data" here, "Restore from file" there.
- Uninstalling keeps your novels. They are in `%LOCALAPPDATA%\literary-translator`
  (Windows) or `~/.local/share/literary-translator` (Linux), unless you chose another folder.
- Something went wrong? Settings → «حول التطبيق» → "Open logs folder". Logs record
  errors, not your text, but look through `engine.log` before you send it to anyone.

## Development

See [CLAUDE.md](CLAUDE.md). Releasing: set the version with
`npm version X.Y.Z --no-git-tag-version` in `app/` (the only place it is kept), commit, and
push the tag `vX.Y.Z`. GitHub Actions builds the installers into a draft release. Before
publishing it, go through [docs/windows-test.md](docs/windows-test.md). Publishing the draft is
what makes "check for updates" in installed apps offer the new version.

Updates are signed. The workflow needs the repository secret `TAURI_SIGNING_PRIVATE_KEY` (the
content of the updater private key; its public half is in `app/src-tauri/tauri.conf.json`).
Losing the private key means installed apps can no longer be updated automatically.
