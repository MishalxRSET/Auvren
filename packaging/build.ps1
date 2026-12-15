# Builds Auvren.exe (and, if Inno Setup is installed, the installer).
#
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1            full release
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Lite     smaller release
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Dev      fast rebuild while hacking
#
# The three shapes:
#   full  (default)  bundles everything optional: on-device speech, the
#                    wake-word engine, the tray, PDF reading
#   -Lite            leaves those out — a much smaller download; the browser
#                    does the listening
#   -Dev             for iterating: reuses the build venv and node_modules
#                    as they are, skips PyInstaller's --clean, skips the
#                    installer. First run is as slow as a release; later
#                    runs only rebuild what changed. Combine with -Lite.
#
# Every stage prints a timestamp and its duration, every command's exit code
# is checked (a failure stops the build and says which stage), everything is
# also written to packaging\build-logs\build-<stamp>.log, and the packed
# program is started once and must serve its page before the build counts as
# good (-SkipSmoke skips that check).
#
# Output: dist\Auvren\Auvren.exe, and dist\Auvren-Setup.exe if Inno Setup 6
# (https://jrsoftware.org/isinfo.php) is installed. Nothing is uploaded.

param([switch]$Lite, [switch]$Dev, [switch]$SkipSmoke)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

# ── the log ────────────────────────────────────────────────────────────────
$logDir = Join-Path $repo "packaging\build-logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$flavour = if ($Lite) { "lite" } else { "full" }
if ($Dev) { $flavour = "$flavour-dev" }
$log = Join-Path $logDir ("build-{0}-{1}.log" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $flavour)
Start-Transcript -Path $log | Out-Null
Write-Host "Build log: $log"

# ── helpers ────────────────────────────────────────────────────────────────
$script:stages = @()

function Exec([scriptblock]$cmd) {
    # Run one native command and refuse to continue if it failed. PowerShell
    # does NOT stop on a native command's non-zero exit by itself — that is
    # how a failed `npm ci` used to scroll past and the build "succeed".
    & $cmd
    if ($LASTEXITCODE -ne 0) { throw "command failed (exit ${LASTEXITCODE}): $cmd" }
}

function Stage([string]$name, [scriptblock]$body) {
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    Write-Host ("`n[{0}] ── {1}" -f (Get-Date -Format "HH:mm:ss"), $name)
    & $body
    $sw.Stop()
    $script:stages += [pscustomobject]@{ Stage = $name; Seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1) }
    Write-Host ("[{0}] ── {1}: {2:n1}s" -f (Get-Date -Format "HH:mm:ss"), $name, $sw.Elapsed.TotalSeconds)
}

try {
    # ── Python build environment ───────────────────────────────────────────
    $venv = Join-Path $repo ".build-venv"
    $py = Join-Path $venv "Scripts\python.exe"
    $venvExisted = Test-Path $py

    Stage "Python build environment" {
        if (-not $venvExisted) {
            Exec { python -m venv $venv }
        }
        if ($Dev -and $venvExisted) {
            Write-Host "-Dev: reusing .build-venv as it is (delete it to force a reinstall)"
        } else {
            Exec { & $py -m pip install --upgrade pip --quiet }
            Exec { & $py -m pip install -r requirements.txt -r requirements-build.txt }
            if (-not $Lite) {
                foreach ($extra in "requirements-stt.txt", "requirements-wakeword.txt",
                                   "requirements-tray.txt", "requirements-notes.txt") {
                    if (Test-Path $extra) { Exec { & $py -m pip install -r $extra } }
                }
            }
        }
    }

    # ── the page ───────────────────────────────────────────────────────────
    Stage "Frontend" {
        Push-Location frontend
        try {
            if ($Dev -and (Test-Path "node_modules")) {
                Write-Host "-Dev: reusing node_modules as it is"
            } else {
                Exec { npm ci }
            }
            Exec { npm run build }
        } finally { Pop-Location }
    }

    # ── packing ────────────────────────────────────────────────────────────
    Stage "PyInstaller" {
        # --clean throws PyInstaller's cache away: right for a release, a
        # pure cost when iterating (-Dev), where the cache is the speed-up.
        $cleanArgs = @(); if (-not $Dev) { $cleanArgs = @("--clean") }
        Exec { & $py -m PyInstaller --noconfirm @cleanArgs --distpath dist --workpath build packaging\auvren.spec }
    }

    # ── does it actually run? ──────────────────────────────────────────────
    if ($SkipSmoke) {
        Write-Host "`nSmoke test skipped (-SkipSmoke)."
    } else {
        Stage "Smoke test" {
            $exe = Join-Path $repo "dist\Auvren\Auvren.exe"
            $cli = Join-Path $repo "dist\Auvren\auvren-cli.exe"
            $home2 = Join-Path ([System.IO.Path]::GetTempPath()) ("auvren-smoke-" + (Get-Random))
            $old = @{}
            $smokeEnv = @{ AUVREN_HOME = $home2; JARVIS_BRAIN_AUTOSTART = "0";
                           AUVREN_SUMMON = "0"; AUVREN_TRAY = "0"; AUVREN_HOTKEY = "off";
                           WAKE_WORD = "off"; STT_ENGINE = "browser"; JARVIS_PORT = "8367" }
            foreach ($k in $smokeEnv.Keys) {
                $old[$k] = [Environment]::GetEnvironmentVariable($k)
                [Environment]::SetEnvironmentVariable($k, $smokeEnv[$k])
            }
            $proc = $null
            try {
                $proc = Start-Process -FilePath $exe -ArgumentList "--background" -PassThru
                $ok = $false
                foreach ($i in 1..60) {
                    try {
                        $r = Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:8367/" -TimeoutSec 2
                        if ($r.StatusCode -eq 200) { $ok = $true; break }
                    } catch {}
                    Start-Sleep -Seconds 1
                }
                if (-not $ok) {
                    Get-Content (Join-Path $home2 "data\logs\auvren.log") -ErrorAction SilentlyContinue |
                        Select-Object -Last 40
                    Get-Content (Join-Path $home2 "data\logs\auvren.out") -ErrorAction SilentlyContinue |
                        Select-Object -Last 40
                    throw "the packed Auvren.exe did not serve its page within 60s (its log is above)"
                }
                Write-Host "The packed app served its page."
                & $cli --helper console-keys 1 hello
                if ($LASTEXITCODE -ne 2) { throw "the key helper did not refuse a bad key (exit $LASTEXITCODE)" }
                Write-Host "The key helper refuses a bad key, as it should."
            } finally {
                if ($proc) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
                foreach ($k in $old.Keys) { [Environment]::SetEnvironmentVariable($k, $old[$k]) }
                Remove-Item -Recurse -Force $home2 -ErrorAction SilentlyContinue
            }
        }
    }

    # ── the installer ──────────────────────────────────────────────────────
    if ($Dev) {
        Write-Host "`n-Dev: skipping the installer (dist\Auvren runs as it is)."
    } else {
        $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
                  "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } |
                Select-Object -First 1
        if ($iscc) {
            Stage "Inno Setup installer" {
                # The version lives in version.py alone; the installer records it,
                # and reads it back on an upgrade (see auvren.iss, StopAuvren).
                $version = (& $py -c "import version; print(version.__version__)").Trim()
                if ($LASTEXITCODE -ne 0 -or -not $version) { throw "could not read version.py" }
                Write-Host "Auvren $version"
                Exec { & $iscc "/DAppVersion=$version" packaging\auvren.iss }
            }
        } else {
            Write-Host "`nInno Setup 6 is not installed, so no installer was made (the dist\Auvren folder runs as it is)."
        }
    }

    # ── summary ────────────────────────────────────────────────────────────
    Write-Host "`n── Build summary ($flavour) ──"
    $script:stages | ForEach-Object { Write-Host ("  {0,-26} {1,8:n1}s" -f $_.Stage, $_.Seconds) }
    $total = ($script:stages | Measure-Object -Property Seconds -Sum).Sum
    Write-Host ("  {0,-26} {1,8:n1}s" -f "total", $total)
    $dist = Join-Path $repo "dist\Auvren"
    if (Test-Path $dist) {
        $mb = [math]::Round((Get-ChildItem -Recurse $dist | Measure-Object -Property Length -Sum).Sum / 1MB)
        Write-Host "  dist\Auvren              $mb MB"
    }
    $setup = Join-Path $repo "dist\Auvren-Setup.exe"
    if (Test-Path $setup) {
        Write-Host ("  dist\Auvren-Setup.exe    {0} MB" -f [math]::Round((Get-Item $setup).Length / 1MB))
    }
    Write-Host "  log                      $log"
} finally {
    Stop-Transcript | Out-Null
}
