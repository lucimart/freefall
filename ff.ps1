# Freefall launcher for Windows: DeepSeek flash plans, Jev (TypeSafe) decides.
#
#   .\ff.ps1 -Tray                                          # tray app: hold Ctrl+Space and speak
#   .\ff.ps1 -Tray -DryRun                                  # tray app starting in dry-run (Live is the default)
#   .\ff.ps1 -Tray -Stop                                    # quit a running tray app
#   .\ff.ps1 "open Calculator and compute 12*7"            # one task, dry run: plans, posts nothing
#   .\ff.ps1 -Live "open Notepad and type hello"            # real mouse and keyboard (asks first)
#   .\ff.ps1 -Doctor
#   .\ff.ps1 -NoOverlay "..."                               # hide the on-screen companion
#
# Keys are read from the User environment, never written here:
#   [Environment]::SetEnvironmentVariable('DEEPSEEK_API_KEY', '<key>', 'User')
#   [Environment]::SetEnvironmentVariable('TYPESAFE_API_KEY', '<key>', 'User')
# Speech-to-text runs locally (faster-whisper), so no key is needed for the voice.
# Esc twice stops everything; touching the mouse or keyboard pauses it.
param(
    [Parameter(Position = 0)][string]$Text,
    [switch]$Live,
    [switch]$DryRun,
    [switch]$Tray,
    [switch]$Stop,
    [switch]$Doctor,
    [switch]$NoOverlay,
    [string]$Provider = $(if ($env:FREEFALL_PROVIDER) { $env:FREEFALL_PROVIDER } else { "deepseek:deepseek-flash" }),
    [string]$Decider = $(if ($env:FREEFALL_DECIDER) { $env:FREEFALL_DECIDER } else { "jev" }),
    [string]$Stt = $(if ($env:FREEFALL_STT) { $env:FREEFALL_STT } else { "whisper:large-v3-turbo" })
)

$ErrorActionPreference = "Stop"
$env:PYTHONIOENCODING = "utf-8"
foreach ($name in "OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "DEEPSEEK_API_KEY", "FREEFALL_TTS_VOICE_ES", "FREEFALL_TTS_VOICE_EN", "FREEFALL_MIC", "FREEFALL_DUMP_FRAMES") {
    if (-not [Environment]::GetEnvironmentVariable($name, "Process")) {
        $v = [Environment]::GetEnvironmentVariable($name, "User")
        if ($v) { [Environment]::SetEnvironmentVariable($name, $v, "Process") }
    }
}

$venv = Join-Path $PSScriptRoot ".venv\Scripts"
$ff = Join-Path $venv "freefall.exe"
if (-not (Test-Path $ff)) { throw "Run: uv venv .venv --python 3.13; uv pip install --python .venv\Scripts\python.exe -e "".[dev,voice,local-stt,gpu-stt]""" }

function Get-TrayProcess {
    Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" |
        Where-Object { $_.CommandLine -match 'freefall\.cli tray' }
}

if ($Tray) {
    $running = Get-TrayProcess
    if ($Stop) {
        if ($running) { $running | ForEach-Object { Stop-Process -Id $_.ProcessId }; "Freefall tray stopped." } else { "Not running." }
        exit 0
    }
    if ($running) { "Already running (pid $($running.ProcessId -join ', ')). Use -Tray -Stop first."; exit 0 }
    $trayArgs = @("-m", "freefall.cli", "tray", "--provider", $Provider, "--decider", $Decider, "--stt", $Stt)
    $trayArgs += $(if ($DryRun) { "--dry-run" } else { "--live" })
    Start-Process -FilePath (Join-Path $venv "pythonw.exe") -ArgumentList $trayArgs -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
    "Freefall tray started. Hold Ctrl+Space (Ctrl+Alt+Space if another app owns it; the tray notification says which) and speak."
    "Log: $env:LOCALAPPDATA\Freefall\tray.log"
    exit 0
}

if ($Doctor) { $env:FREEFALL_PROVIDER = $Provider; $env:FREEFALL_DECIDER = $Decider; & $ff doctor; exit $LASTEXITCODE }

$runArgs = @("run", "--provider", $Provider, "--decider", $Decider)
$runArgs += $(if ($Live) { "--live" } else { "--dry-run" })
if ($NoOverlay) { $runArgs += "--no-overlay" }
if ($Text) { $runArgs += @("--text", $Text) } else { throw "Give a task in quotes, or use -Tray." }
& $ff @runArgs
exit $LASTEXITCODE
