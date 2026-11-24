# Installs the app silently, starts it, checks that its engine runs on localhost only,
# closes it, checks that no engine is left, and uninstalls it keeping the user's data.
# Used by CI on a fresh Windows runner; it does not translate (no Ollama there).
param([Parameter(Mandatory)] [string] $Installer)
$ErrorActionPreference = "Stop"

function Wait-Until([scriptblock] $Condition, [int] $Seconds, [string] $What) {
    $end = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $end) { if (& $Condition) { return }; Start-Sleep -Milliseconds 250 }
    throw "timed out: $What"
}

Write-Host "Installer: $([math]::Round((Get-Item $Installer).Length / 1MB, 1)) MB"
Start-Process $Installer -ArgumentList "/S" -Wait
$folder = Join-Path $env:LOCALAPPDATA "Literary Translator"
$data = Join-Path $env:LOCALAPPDATA "literary-translator"
$exe = Join-Path $folder "literary-translator.exe"
if (-not (Test-Path $exe)) { throw "not installed: $exe" }
Write-Host "Installed size: $([math]::Round((Get-ChildItem $folder -Recurse | Measure-Object Length -Sum).Sum / 1MB)) MB"

$clock = [System.Diagnostics.Stopwatch]::StartNew()
$app = Start-Process $exe -PassThru
Wait-Until { Get-Process lt-engine -ErrorAction SilentlyContinue } 60 "engine process"
$engine = Get-Process lt-engine
Wait-Until { Get-NetTCPConnection -OwningProcess $engine.Id -State Listen -ErrorAction SilentlyContinue } 60 "engine port"
$listen = @(Get-NetTCPConnection -OwningProcess $engine.Id -State Listen)
if ($listen.LocalAddress | Where-Object { $_ -ne "127.0.0.1" }) { throw "not only on localhost: $($listen.LocalAddress)" }
$url = "http://127.0.0.1:$($listen[0].LocalPort)"
Wait-Until { try { (Invoke-RestMethod "$url/health?engine_only=true").status -eq "ok" } catch { $false } } 60 "engine health"
Write-Host ("Cold start to a healthy engine: {0:n1} s" -f $clock.Elapsed.TotalSeconds)
$about = Invoke-RestMethod "$url/about"
Write-Host "Version $($about.version), data in $($about.data_folder)"
if (-not (Test-Path (Join-Path $about.log_dir "engine.log"))) { throw "no log file" }
if (-not (Invoke-RestMethod "$url/setup").needed) { throw "the first-run wizard should be needed" }

Write-Host "Closing the window"
[void] $app.CloseMainWindow()
Wait-Until { -not (Get-Process lt-engine -ErrorAction SilentlyContinue) } 20 "engine to stop after closing"

Write-Host "Killing the app must stop the engine too"
$app = Start-Process $exe -PassThru
Wait-Until { Get-Process lt-engine -ErrorAction SilentlyContinue } 60 "second start"
Start-Sleep -Seconds 3
Stop-Process -Id $app.Id -Force
Wait-Until { -not (Get-Process lt-engine -ErrorAction SilentlyContinue) } 20 "engine to stop after a crash"

Write-Host "Uninstalling"
Start-Process (Join-Path $folder "uninstall.exe") -ArgumentList "/S" -Wait
Wait-Until { -not (Test-Path $exe) } 60 "uninstall"
if (-not (Test-Path (Join-Path $data "library.db"))) { throw "uninstalling removed the user's library" }
Write-Host "All checks passed"
