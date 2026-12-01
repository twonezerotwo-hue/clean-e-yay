# Clean E-yAy - LOCAL autostart keeper (ASCII ONLY, project rule #10).
#
# Runs at logon (Startup VBS or Task Scheduler). Idempotent + self-healing:
# every 20s it ensures the local stack is up and starts ONLY what is down.
#
# Stack (LOCAL ONLY - no public tunnel):
#   supervisor      API + tick + learning http://127.0.0.1:9000
#                   ONE process, same as AWS (owner decision 2026-10-02).
#                   Tick/learning run in threads, so the API never freezes.
#   Ollama          local LLM             http://127.0.0.1:11434 (if installed)
#   web             next start .next-prod http://127.0.0.1:4000
#
# BOOT SAFETY (2026-07-21 fix): a cold-boot API needs longer than one 20s tick
# to answer /health (imports + first snapshot, while 3 workers compete for CPU).
# The old logic ran Free-Port on EVERY unhealthy tick, so it killed the API it
# had just started - an endless restart loop that never came up. Now: if the
# process exists we treat it as BOOTING and wait GraceSec before force-healing;
# Free-Port only runs when no process owns the service (a true zombie port).
#
# FAIL-LOUD (same fix): Start-Process failures used to be swallowed by
# SilentlyContinue while the log still claimed "started" - that hid a missing
# venv python for 8 minutes. Now the exe is checked first and the log records
# the real outcome, with the reason on failure.
#
# ASCII rule: PowerShell 5.1 reads BOM-less files as ANSI; multi-byte UTF-8
# would break the parser and silently kill this keeper. Keep this file ASCII.
#
# Logs: logs\*.log under repo root (keeper's own log: logs\keeper.log).
param([switch]$SkipVoiceStudio)

$ErrorActionPreference = "SilentlyContinue"

# ---- single-instance guard (named mutex) -----------------------------------
# Immune to command-line matching quirks: a second keeper fails to acquire the
# mutex and exits. Two keepers must never run together (each would kill the
# other's freshly started services).
$mutex = New-Object System.Threading.Mutex($false, "Local\CleanEyayLocalAutostart")
if (-not $mutex.WaitOne(0)) { exit }

# ---- paths (dynamic root - survives moving the repo) ------------------------
$root = Split-Path -Parent $PSScriptRoot
$py   = Join-Path $root ".venv\Scripts\python.exe"
$node = "C:\Program Files\nodejs\node.exe"
$web  = Join-Path $root "apps\web"
$voiceStudioRoot = Join-Path $env:LOCALAPPDATA "VoiceStudioWorkspace\VoiceStudio\project"
$voiceStudioPy = Join-Path $voiceStudioRoot ".venv\Scripts\python.exe"
$logs = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null

# How long a service may stay unhealthy while its process is alive before we
# treat it as hung and force-restart it.
$GraceSec = 180

function Klog([string]$msg) {
    "[$(Get-Date -Format o)] $msg" | Out-File -Append -Encoding ascii "$logs\keeper.log"
}

Klog "keeper start: root=$root"
if (-not (Test-Path $py))   { Klog "FATAL: venv python yok -> $py (bootstrap gerekli)" }
if (-not (Test-Path $node)) { Klog "WARN: node yok -> $node (web kalkamaz)" }

# ---- helpers ---------------------------------------------------------------
function Test-Http([string]$url, [int]$sec = 5) {
    try { return ((Invoke-WebRequest $url -TimeoutSec $sec -UseBasicParsing).StatusCode -eq 200) }
    catch { return $false }
}
function Free-Port([int]$p) {
    (Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue).OwningProcess |
        Select-Object -Unique | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 1
}
function Get-Procs([string]$exe, [string]$match) {
    $exePath = $null
    if ($exe -and (Test-Path $exe)) {
        $exePath = [IO.Path]::GetFullPath($exe)
    }
    return @(Get-CimInstance Win32_Process -Filter "name='$(Split-Path $exe -Leaf)'" -ErrorAction SilentlyContinue |
        Where-Object {
            if ($_.CommandLine -notlike "*$match*") { return $false }
            # A keeper must not adopt a worker/API belonging to another checkout.
            # Full executable matching is used when the service path is known;
            # legacy tools with a bare executable name keep the old global check.
            if ($exePath) { return $_.ExecutablePath -eq $exePath }
            return $true
        })
}
# @() is required: a single match is unrolled to one CimInstance, and on Windows
# PowerShell 5.1 (what the Startup VBS runs) its .Count is $null -> always "not
# running". pwsh 7 hid this: no migration, duplicate starts during boot.
function Proc-Running([string]$exe, [string]$match) { return (@(Get-Procs $exe $match).Count -gt 0) }
function Kill-Procs([string]$exe, [string]$match) {
    Get-Procs $exe $match | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

# Start a service, but only if its executable exists. Logs the real outcome so
# the log never claims success for a start that actually failed.
function Start-Svc([string]$label, [string]$exe, [string[]]$argList, [string]$workDir,
                   [string]$outLog, [string]$errLog) {
    if (-not (Test-Path $exe)) { Klog "$label BASLATILAMADI: exe yok -> $exe"; return $false }
    try {
        Start-Process -WindowStyle Hidden -FilePath $exe -ArgumentList $argList `
            -WorkingDirectory $workDir `
            -RedirectStandardOutput $outLog -RedirectStandardError $errLog -ErrorAction Stop
        Klog "$label baslatildi"
        return $true
    } catch {
        Klog "$label BASLATILAMADI: $($_.Exception.Message)"
        return $false
    }
}

# Ensure an HTTP service: start it when nothing owns it; if a process exists but
# is not answering yet, let it boot (GraceSec) before force-restarting.
function Ensure-HttpSvc([string]$label, [string]$url, [int]$port, [string]$exe, [string]$match,
                        [string[]]$argList, [string]$workDir, [string]$outLog, [string]$errLog,
                        [ref]$downSince) {
    if (Test-Http $url 5) { $downSince.Value = $null; return }

    if (-not (Proc-Running $exe $match)) {
        Free-Port $port            # only when no process owns it (true zombie port)
        if (Start-Svc $label $exe $argList $workDir $outLog $errLog) { $downSince.Value = Get-Date }
        return
    }

    # Process alive but not answering yet -> it is booting; start the grace clock.
    if ($null -eq $downSince.Value) { $downSince.Value = Get-Date; return }
    if (((Get-Date) - $downSince.Value).TotalSeconds -gt $GraceSec) {
        Klog "$label $GraceSec sn+ saglksiz (surec canli) -> zorla yeniden baslatiliyor"
        Kill-Procs $exe $match
        Free-Port $port
        if (Start-Svc $label $exe $argList $workDir $outLog $errLog) { $downSince.Value = Get-Date }
        else { $downSince.Value = $null }
    }
}

# ---- shared env for all child services -------------------------------------
$env:PYTHONPATH = $root

# .env -> process environment, so every child service inherits it.  The Python
# API/tick/learning processes also call the shared loader as a safe fallback;
# this parent-level load keeps supervisor/governor and other child processes
# aligned as well.  Set-only-if-absent means an explicit environment variable
# always wins.
$envFile = Join-Path $root ".env"
if (Test-Path $envFile) {
    $loaded = 0
    foreach ($line in (Get-Content $envFile)) {
        $s = $line.Trim()
        if (-not $s -or $s.StartsWith("#") -or ($s -notmatch "=")) { continue }
        $i = $s.IndexOf("=")
        $k = $s.Substring(0, $i).Trim()
        $v = $s.Substring($i + 1).Trim()
        if (-not $k) { continue }
        if (-not [Environment]::GetEnvironmentVariable($k)) {
            [Environment]::SetEnvironmentVariable($k, $v)
            $loaded++
        }
    }
    Klog "env yuklendi: $loaded degisken (.env)"
    # op_secrets: .env'den tasinan anahtarlar DPAPI kasasinda (yalniz bu Windows kullanicisi
    # cozer). Degerler loglanmaz; ortamda zaten olan deger kazanir.
    $vaultFile = Join-Path $root "data\runtime\secrets_vault.json"
    if (Test-Path $vaultFile) {
        try {
            Add-Type -AssemblyName System.Security
            $vault = Get-Content $vaultFile -Raw | ConvertFrom-Json
            $fromVault = 0
            foreach ($p in $vault.PSObject.Properties) {
                if (-not [Environment]::GetEnvironmentVariable($p.Name)) {
                    $plain = [System.Security.Cryptography.ProtectedData]::Unprotect(
                        [Convert]::FromBase64String($p.Value), $null,
                        [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
                    [Environment]::SetEnvironmentVariable($p.Name, [System.Text.Encoding]::UTF8.GetString($plain))
                    $fromVault++
                }
            }
            Klog "kasa yuklendi: $fromVault anahtar (DPAPI)"
        } catch {
            Klog "FATAL: kasa cozulemedi -> $vaultFile ($($_.Exception.Message))"
        }
    }
} else {
    # FAIL-LOUD (project rule): a missing .env is not a warning - it silently
    # reverts every flag to its OFF default and drops every provider key.
    Klog "FATAL: .env yok -> $envFile (tum bayraklar OFF, saglayici anahtarlari yok)"
}
# DEV_CORS is deliberately NOT set: this keeper runs an ALWAYS-ON service, and
# DEV_CORS=true makes the API answer every origin (allow_origins=["*"]). With
# no API_AUTH_TOKEN in the environment the write-auth middleware is a no-op, so
# a wide-open CORS would let any visited web page read state-changing responses
# from 127.0.0.1:9000. Unset => code falls back to the 127.0.0.1:4000 /
# localhost:4000 whitelist, which is all the local dashboard needs.
$env:PATH       = "C:\Program Files\nodejs;" + $env:PATH
# certifi -> SSL_CERT_FILE so live providers do not fail CERTIFICATE_VERIFY_FAILED
if (Test-Path $py) { $cert = & $py -m certifi 2>$null; if ($cert) { $env:SSL_CERT_FILE = $cert } }
$env:NEXT_DIST_DIR = ".next-prod"
# Local-only: the web server hands API_AUTH_TOKEN to the dashboard on THIS machine
# (same-origin, loopback, localhost:4000 only - see apps/web/app/api/local-auth).
# ngrok/phone requests do not get it; AWS never sets this flag.
$env:WEB_LOCAL_WRITE_AUTH = "1"
# supervisor binds 0.0.0.0 by default (AWS); local stays on loopback only.
$env:API_HOST = "127.0.0.1"
$env:API_PORT = "9000"

# ---- one-time migration: separate processes -> supervisor ------------------
# Older keepers ran API (uvicorn), tick_worker, learning loop and governor as
# separate processes. Left alive they would hold port 9000 (health stays green,
# supervisor never starts) and the tick lock. Stop them once, here.
$migrated = $false
foreach ($m in @("apps.api.main:app", "apps.tick_worker.main", "apps.learning_worker.loop", "apps.governor_worker")) {
    if (Proc-Running $py $m) {
        Kill-Procs $py $m
        Klog "eski ayri surec durduruldu: $m"
        $migrated = $true
    }
}
# The venv launcher may leave its real python child behind: free the API port
# and stop the old tick by the pid in its own lock file.
if ($migrated) {
    Free-Port 9000
    $tickLock = Join-Path $root "data\runtime\tick_worker.lock"
    if (Test-Path $tickLock) {
        $lockPid = 0
        [int]::TryParse(((Get-Content $tickLock -Raw) -split "\|")[0], [ref]$lockPid) | Out-Null
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$lockPid" -ErrorAction SilentlyContinue
        if ($p -and $p.CommandLine -like "*apps.tick_worker.main*") {
            Stop-Process -Id $lockPid -Force -ErrorAction SilentlyContinue
            Klog "eski tick sureci durduruldu (kilit pid=$lockPid)"
        }
    }
}

# ---- keeper loop -----------------------------------------------------------
$apiDown = $null
$voiceStudioDown = $null
$webDown = $null

# ngrok tunnel (dashboard from phone). Binary is gitignored, so a fresh clone
# has no tunnel until it is restored - the block above no-ops in that case.
# Reserved domain: same URL as before the reinstall, so the phone bookmark works.
$ngrok    = Join-Path $root "tools\ngrok.exe"
$ngrokCfg = "$env:LOCALAPPDATA\ngrok\ngrok.yml"
$ngrokUrl = "https://mobster-ipad-transform.ngrok-free.dev"
$script:ngrokWarned = $false

while ($true) {
    # A game-mode pause must also block scheduled/self-healing restarts.
    if (Test-Path (Join-Path $env:LOCALAPPDATA "ToucheLocalRunner\cs2-game-state.json")) {
        try {
            $gameState = Get-Content (Join-Path $env:LOCALAPPDATA "ToucheLocalRunner\cs2-game-state.json") -Raw | ConvertFrom-Json
            $SkipVoiceStudio = -not $gameState.Voice
        } catch { Klog "WARN: game-mode state could not be read; services remain paused" }
        Start-Sleep -Seconds 3
        continue
    }
    # supervisor - API + tick + learning in one process (health = API answers)
    Ensure-HttpSvc "supervisor" "http://127.0.0.1:9000/api/v1/health" 9000 $py "apps.supervisor" `
        @("-m","apps.supervisor") `
        $root "$logs\supervisor.out.log" "$logs\supervisor.err.log" ([ref]$apiDown)

    # VoiceStudio backend only; the Electron UI is not required for TTS.
    if ((-not $SkipVoiceStudio) -and (Test-Path $voiceStudioPy)) {
        $savedPythonPath = $env:PYTHONPATH
        try {
            Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
            Ensure-HttpSvc "voicestudio" "http://127.0.0.1:3900/health" 3900 $voiceStudioPy "uvicorn main:app" `
                @("-m","uvicorn","main:app","--app-dir","backend","--host","127.0.0.1","--port","3900") `
                $voiceStudioRoot "$logs\voicestudio.out.log" "$logs\voicestudio.err.log" ([ref]$voiceStudioDown)
        } finally {
            $env:PYTHONPATH = $savedPythonPath
        }
    }

    # Ollama - local LLM for chat/persona narration (dead process => robotic chat)
    $ollama = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"
    if ((Test-Path $ollama) -and -not (Test-Http "http://127.0.0.1:11434/api/tags" 3)) {
        if (-not (Proc-Running "ollama.exe" "serve")) {
            Start-Svc "ollama" $ollama @("serve") $root "$logs\ollama.out.log" "$logs\ollama.err.log" | Out-Null
        }
    }

    # web - production build (next start from .next-prod; stable, no HMR rot)
    # Match this checkout's production listener, not an unrelated Next dev
    # server (for example a different project on port 3000).  The old broad
    # "next" match made the keeper believe the web service was alive and it
    # never started the C:\dev\clean-e-yay build.
    Ensure-HttpSvc "web" "http://127.0.0.1:4000/" 4000 $node "start -p 4000" `
        @("node_modules/next/dist/bin/next","start","-p","4000","-H","127.0.0.1") `
        $web "$logs\web.out.log" "$logs\web.err.log" ([ref]$webDown)

    # ngrok - phone access to the dashboard (owner request 2026-07-21).
    # Services bind 127.0.0.1 ONLY, so nothing outside this box can reach them;
    # the tunnel is the single deliberate exception. Started AFTER web so the
    # first request does not hit a dead port. Reserved domain keeps the phone
    # bookmark stable across restarts.
    #
    # SECURITY: this publishes the dashboard to the INTERNET, not just the LAN.
    # Writes (POST/PUT/PATCH/DELETE) are protected by API_AUTH_TOKEN, but READS
    # are open to anyone who knows the URL. Turn the tunnel off by deleting
    # tools\ngrok.exe (this block then no-ops) or by removing this block.
    #
    # Needs a one-time credential the repo cannot carry:
    #   tools\ngrok.exe config add-authtoken <token from dashboard.ngrok.com>
    # Without it ngrok exits immediately; we log that instead of looping silently.
    if (Test-Path $ngrok) {
        if (-not (Proc-Running "ngrok.exe" "http")) {
            if (Test-Path $ngrokCfg) {
                Start-Svc "ngrok" $ngrok @("http","4000","--url=$ngrokUrl") `
                    $root "$logs\ngrok.out.log" "$logs\ngrok.err.log" | Out-Null
            } elseif (-not $script:ngrokWarned) {
                Klog "ngrok atlandi: authtoken yok -> tools\ngrok.exe config add-authtoken <token>"
                $script:ngrokWarned = $true
            }
        }
    }

    Start-Sleep -Seconds 20
}
