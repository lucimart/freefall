# Freefall launcher for Windows: DeepSeek flash plans, Jev (TypeSafe) decides.
#
#   .\ff.ps1 "open Calculator and compute 12*7"            # dry run: plans, posts nothing
#   .\ff.ps1 -Live "open Notepad and type hello"            # real mouse and keyboard (asks first)
#   .\ff.ps1 -Voice -Live                                   # talk instead of typing (needs an STT key)
#   .\ff.ps1 -Doctor
#   .\ff.ps1 -NoOverlay "..."                               # hide the on-screen companion
#
# Keys are read from the User environment, never written here:
#   [Environment]::SetEnvironmentVariable('DEEPSEEK_API_KEY', '<key>', 'User')
#   [Environment]::SetEnvironmentVariable('TYPESAFE_API_KEY', '<key>', 'User')
# Esc twice stops everything; touching the mouse or keyboard pauses it.
param(
    [Parameter(Position = 0)][string]$Text,
    [switch]$Live,
    [switch]$Voice,
    [switch]$Doctor,
    [switch]$NoOverlay,
    [string]$Provider = $(if ($env:FREEFALL_PROVIDER) { $env:FREEFALL_PROVIDER } else { "deepseek:deepseek-flash" }),
    [string]$Decider = $(if ($env:FREEFALL_DECIDER) { $env:FREEFALL_DECIDER } else { "jev" })
)

$ErrorActionPreference = "Stop"
$env:PYTHONIOENCODING = "utf-8"
foreach ($name in "OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "DEEPSEEK_API_KEY") {
    if (-not [Environment]::GetEnvironmentVariable($name, "Process")) {
        $v = [Environment]::GetEnvironmentVariable($name, "User")
        if ($v) { [Environment]::SetEnvironmentVariable($name, $v, "Process") }
    }
}

$ff = Join-Path $PSScriptRoot ".venv\Scripts\freefall.exe"
if (-not (Test-Path $ff)) { throw "Run: uv venv .venv --python 3.13; uv pip install --python .venv\Scripts\python.exe -e "".[dev,voice]""" }

if ($Doctor) { $env:FREEFALL_PROVIDER = $Provider; $env:FREEFALL_DECIDER = $Decider; & $ff doctor; exit $LASTEXITCODE }

$runArgs = @("run", "--provider", $Provider, "--decider", $Decider)
$runArgs += $(if ($Live) { "--live" } else { "--dry-run" })
if ($NoOverlay) { $runArgs += "--no-overlay" }
if ($Voice) { $runArgs += "--voice" } elseif ($Text) { $runArgs += @("--text", $Text) } else { throw "Give a task in quotes, or -Voice." }
& $ff @runArgs
exit $LASTEXITCODE
