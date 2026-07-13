<#
.SYNOPSIS
    JARVIS-AI-OS setup script (Windows / PowerShell).

.DESCRIPTION
    Creates a virtualenv, installs the project (+ dev/keyring/image extras),
    sets up .env, and runs the test suite to confirm everything works.
    Safe to re-run any time - it only ever touches .\.venv and .\.env.

.PARAMETER SkipTests
    Install everything but don't run pytest at the end.

.PARAMETER NoImage
    Skip the optional Pillow ("image") extra.

.PARAMETER NoKeyring
    Skip the optional keyring extra.

.PARAMETER WithRust
    Also try to build the optional Rust hotpath extension (requires cargo).

.EXAMPLE
    .\setup.ps1
.EXAMPLE
    .\setup.ps1 -SkipTests
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\setup.ps1
#>

[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$NoImage,
    [switch]$NoKeyring,
    [switch]$WithRust
)

$ErrorActionPreference = "Stop"

function Write-Info { param([string]$Message) Write-Host "[*] $Message" -ForegroundColor Cyan }
function Write-Ok   { param([string]$Message) Write-Host "[OK] $Message" -ForegroundColor Green }
function Write-Warn { param([string]$Message) Write-Host "[!] $Message" -ForegroundColor Yellow }
function Write-Fail { param([string]$Message) Write-Host "[FAIL] $Message" -ForegroundColor Red; exit 1 }

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

# ---------------------------------------------------------------------------
# 1. Locate a usable Python (>= 3.11)
# ---------------------------------------------------------------------------
Write-Info "Looking for Python 3.11+ ..."

function Test-PythonVersion {
    param([string]$Command, [string[]]$ArgsList = @())
    try {
        $checkArgs = $ArgsList + @("-c", "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)")
        & $Command @checkArgs 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

$PythonCmd = $null
$PythonArgs = @()

# Prefer the Windows "py" launcher with explicit version pins, then fall
# back to whatever "python"/"python3" resolves to on PATH.
$candidates = @(
    @{ Cmd = "py"; Args = @("-3.13") },
    @{ Cmd = "py"; Args = @("-3.12") },
    @{ Cmd = "py"; Args = @("-3.11") },
    @{ Cmd = "python"; Args = @() },
    @{ Cmd = "python3"; Args = @() }
)

foreach ($c in $candidates) {
    if (Get-Command $c.Cmd -ErrorAction SilentlyContinue) {
        if (Test-PythonVersion -Command $c.Cmd -ArgsList $c.Args) {
            $PythonCmd = $c.Cmd
            $PythonArgs = $c.Args
            break
        }
    }
}

if (-not $PythonCmd) {
    Write-Fail "Could not find a Python 3.11+ interpreter. Install it from https://www.python.org/downloads/ (check 'Add python.exe to PATH' during install) and re-run this script."
}

$fullVersionArgs = $PythonArgs + @("-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])")
$PyVersion = & $PythonCmd @fullVersionArgs
Write-Ok "Using '$PythonCmd $($PythonArgs -join ' ')' (Python $PyVersion)"

# ---------------------------------------------------------------------------
# 2. Create / reuse the virtualenv
# ---------------------------------------------------------------------------
$VenvDir = Join-Path $ScriptDir ".venv"

if (Test-Path $VenvDir) {
    Write-Info "Reusing existing virtualenv at .venv"
} else {
    Write-Info "Creating virtualenv at .venv ..."
    $createArgs = $PythonArgs + @("-m", "venv", ".venv")
    & $PythonCmd @createArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Fail "Failed to create virtualenv."
    }
    Write-Ok "Virtualenv created"
}

$VenvPy = Join-Path $VenvDir "Scripts\python.exe"

if (-not (Test-Path $VenvPy)) {
    Write-Fail "Virtualenv looks broken (no $VenvPy). Delete .venv and re-run this script."
}

# ---------------------------------------------------------------------------
# 3. Install the project
# ---------------------------------------------------------------------------
Write-Info "Upgrading pip ..."
& $VenvPy -m pip install --quiet --upgrade pip
if ($LASTEXITCODE -ne 0) { Write-Fail "Failed to upgrade pip" }

$extrasList = @("dev")
if (-not $NoKeyring) { $extrasList += "keyring" }
if (-not $NoImage)   { $extrasList += "image" }
$extras = ($extrasList -join ",")

Write-Info "Installing jarvis-ai-os in editable mode with extras: [$extras] ..."
& $VenvPy -m pip install --quiet -e ".[$extras]"
if ($LASTEXITCODE -ne 0) {
    Write-Fail "pip install failed. Check the error above - common causes: no internet access, or an outdated pip/setuptools (try deleting .venv and re-running this script)."
}
Write-Ok "Package installed"

# ---------------------------------------------------------------------------
# 4. Optional: build the Rust hotpath extension
# ---------------------------------------------------------------------------
if ($WithRust) {
    if (Get-Command cargo -ErrorAction SilentlyContinue) {
        Write-Info "Building optional Rust hotpath extension ..."
        & $VenvPy -m pip install --quiet maturin
        Push-Location (Join-Path $ScriptDir "rust\hotpath")
        try {
            $maturinExe = Join-Path $VenvDir "Scripts\maturin.exe"
            & $maturinExe develop --release
            if ($LASTEXITCODE -eq 0) {
                Write-Ok "Rust hotpath extension built"
            } else {
                Write-Warn "Rust hotpath build failed - continuing without it (this is a supported, fully-functional degraded mode)."
            }
        } finally {
            Pop-Location
        }
    } else {
        Write-Warn "-WithRust given but 'cargo' was not found on PATH - skipping (install Rust from https://rustup.rs if you want this). JARVIS runs fine without it."
    }
}

# ---------------------------------------------------------------------------
# 5. Set up .env
# ---------------------------------------------------------------------------
$EnvFile = Join-Path $ScriptDir ".env"
$EnvExample = Join-Path $ScriptDir ".env.example"

if (Test-Path $EnvFile) {
    Write-Info ".env already exists - leaving it untouched"
} elseif (Test-Path $EnvExample) {
    Copy-Item $EnvExample $EnvFile
    Write-Ok "Created .env from .env.example (all keys optional - edit later or run 'python -m jarvis setup')"
} else {
    Write-Warn "No .env.example found - skipping .env creation"
}

# ---------------------------------------------------------------------------
# 6. Run the test suite
# ---------------------------------------------------------------------------
if ($SkipTests) {
    Write-Warn "Skipping test suite (-SkipTests given)"
} else {
    Write-Info "Running test suite (this can take a minute) ..."
    & $VenvPy -m pytest jarvis/tests -q
    if ($LASTEXITCODE -eq 0) {
        Write-Ok "All tests passed"
    } else {
        Write-Fail "Tests failed - see output above. Re-run with '.\setup.ps1 -SkipTests' to skip this step, or paste the failure output back for help fixing it."
    }
}

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
Write-Host ""
Write-Ok "Setup complete."
Write-Host @"

Next steps:
  1. Activate the virtualenv in new shells:
       .venv\Scripts\Activate.ps1
     (If script execution is blocked, run once as admin:
       Set-ExecutionPolicy -Scope CurrentUser RemoteSigned)
  2. (Optional) Configure API keys:
       python -m jarvis setup
  3. Run JARVIS:
       python -m jarvis run --cli
  4. Check health any time:
       python -m jarvis healthcheck

"@
