# Windows release test (clean VM)

Do this on a fresh Windows 10 or 11 VM (no Python, no Node, no Ollama) with at least
12 GB of memory and 25 GB free, before publishing a release. CI already checks silent
install, start, closing, crash and uninstall (`packaging/windows-install-test.ps1`), but it
can't download models or translate.

Version: ________  Windows: ________  Date: ________

| # | Do | Expect | OK |
|---|---|---|---|
| 1 | Run the installer | SmartScreen warning as described in the README; installs without administrator rights | |
| 2 | Open the app | No console window; the wizard appears. Time from click to wizard: ______ s | |
| 3 | Keep the suggested folder, Next | Step 2 says Ollama isn't installed | |
| 4 | "صفحة تنزيل Ollama" | The browser opens ollama.com/download | |
| 5 | "ثبّت Ollama تلقائيًا"; press "إيقاف" during the download, then "متابعة التنزيل" | The bar resumes where it stopped, not from 0 | |
| 6 | Let it finish | "يتحقّق…", then Ollama's own small install window (no administrator prompt, no SmartScreen); the step turns green by itself. Time from click to green: ______ min | |
| 7 | Choose the lighter model, download all | Progress bars move; "إيقاف" then "متابعة التنزيل" resumes | |
| 8 | Create a project, add a TXT chapter, "add and start translating" | The chapter is translated; Arabic is right to left | |
| 9 | Edit and approve a paragraph, close and reopen the app | The edit is there | |
| 10 | Task Manager after closing | No `lt-engine.exe` left | |
| 11 | Kill `literary-translator.exe` in Task Manager | `lt-engine.exe` disappears within seconds | |
| 12 | Kill `lt-engine.exe` while the app is open | "توقّف محرّك الترجمة" appears; restart works | |
| 13 | Settings → Models | GPU/CPU split shown after a translation | |
| 14 | Settings → Data: back up now, export all, restore from that zip | Works; the app reloads with the same novels | |
| 15 | Settings → About: open logs folder | Explorer opens the folder with `engine.log` | |
| 16 | Export the novel as EPUB and DOCX (native save dialog) | Both open | |
| 17 | Quit Ollama, reopen the app | The "Ollama isn't running" screen, with "check again" | |
| 18 | Install the same version over itself | Novels still there | |
| 19 | Settings → About → "التحقق من وجود تحديث" (with an older version installed, after the new release is published) | Shows the new version; "تنزيل وتثبيت" downloads, installs without questions and reopens the app with the novels intact; About shows the new version | |
| 20 | Uninstall | App gone; `%LOCALAPPDATA%\literary-translator\library.db` still there | |
