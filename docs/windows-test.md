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
| 5 | Install and start Ollama, return | The step turns green by itself within a few seconds | |
| 6 | Choose the lighter model, download all | Progress bars move; "إيقاف" then "متابعة التنزيل" resumes | |
| 7 | Create a project, add a TXT chapter, "add and start translating" | The chapter is translated; Arabic is right to left | |
| 8 | Edit and approve a paragraph, close and reopen the app | The edit is there | |
| 9 | Task Manager after closing | No `lt-engine.exe` left | |
| 10 | Kill `literary-translator.exe` in Task Manager | `lt-engine.exe` disappears within seconds | |
| 11 | Kill `lt-engine.exe` while the app is open | "توقّف محرّك الترجمة" appears; restart works | |
| 12 | Settings → Models | GPU/CPU split shown after a translation | |
| 13 | Settings → Data: back up now, export all, restore from that zip | Works; the app reloads with the same novels | |
| 14 | Settings → About: open logs folder | Explorer opens the folder with `engine.log` | |
| 15 | Export the novel as EPUB and DOCX (native save dialog) | Both open | |
| 16 | Quit Ollama, reopen the app | The "Ollama isn't running" screen, with "check again" | |
| 17 | Install the same version over itself | Novels still there | |
| 18 | Uninstall | App gone; `%LOCALAPPDATA%\literary-translator\library.db` still there | |
