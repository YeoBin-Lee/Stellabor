# Stellabor installer (Windows PowerShell 5.1 or later), started by install.bat
# Options for testing: -VaultPath <folder> -Yes (answer yes) -SkipPrereq (skip Python, Git and Claude checks) -NoShortcut -NoLaunch
param([string]$VaultPath = "", [switch]$Yes, [switch]$SkipPrereq, [switch]$NoShortcut, [switch]$NoLaunch)
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Template = Join-Path $Here 'Stellabor Vault'

function Ask([string]$q) { if ($Yes) { return $true }; $a = Read-Host "$q (Y/N)"; return ($a -match '^[Yy]') }
function Have([string]$c) { return [bool](Get-Command $c -ErrorAction SilentlyContinue) }
function RefreshPath { $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + "$env:USERPROFILE\.local\bin" }
function Step([string]$t) { Write-Host ""; Write-Host "> $t" -ForegroundColor Cyan }

Write-Host "==============================================" -ForegroundColor DarkCyan
Write-Host "  Stellabor setup" -ForegroundColor White
Write-Host "==============================================" -ForegroundColor DarkCyan
Write-Host "- Stellabor's agents work through Claude Code on this PC. Usage is charged to your own Claude account or API key."
Write-Host "- Agents read, write and run files in the Stellabor vault folder without asking. Rules tell them not to send or delete anything outside it, but this is not a sandbox."
if (-not (Ask "Do you understand this and want to continue?")) { Write-Host "Setup cancelled."; exit 1 }

if (-not (Test-Path $Template)) { throw "The 'Stellabor Vault' folder is not next to this file. Unzip everything and run it from there." }

# 1) Python
Step "Checking Python"
$py = $null; $pyArgs = @()
if (Have 'py') { $py = 'py'; $pyArgs = @('-3') } elseif (Have 'python') { $py = 'python' }
$okPy = $false
if ($py) { try { $okPy = ((& $py @pyArgs -c "import sys;print(sys.version_info>=(3,10))") -eq 'True') } catch { $okPy = $false } }
if (-not $okPy -and -not $SkipPrereq) {
  if (Ask "Python 3.10 or later was not found. Install Python 3.12 with winget?") {
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements; RefreshPath
    if (Have 'py') { $py = 'py'; $pyArgs = @('-3') } else { $py = 'python' }
  } else { Write-Host "Python is required. Install it from https://www.python.org and run this again."; exit 1 }
}
if (-not $py) { throw "Python was not found. Open a new window and run install.bat again." }
Write-Host ("  " + (& $py @pyArgs --version))

# 2) Git
Step "Checking Git"
if (-not (Have 'git') -and -not $SkipPrereq) {
  if (Ask "Git was not found (used to record changes). Install it with winget?") { winget install -e --id Git.Git --accept-package-agreements --accept-source-agreements; RefreshPath }
}
if (Have 'git') { Write-Host ("  " + (git --version)) } else { Write-Host "  No Git: Stellabor works without a change history (you can install it later)." -ForegroundColor Yellow }

# 3) Claude Code
Step "Checking Claude Code"
if (-not (Have 'claude') -and -not $SkipPrereq) {
  if (Ask "Claude Code was not found. Install it with Anthropic's official script (https://claude.ai/install.ps1)?") {
    Invoke-RestMethod https://claude.ai/install.ps1 | Invoke-Expression; RefreshPath
  }
}
if (Have 'claude') { Write-Host ("  " + (claude --version)) } else { Write-Host "  No Claude Code: install it later, then run 'claude auth login'." -ForegroundColor Yellow }

# 4) Vault folder
Step "Creating the Stellabor vault"
if (-not $VaultPath) {
  $def = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Stellabor Vault'
  $in = if ($Yes) { '' } else { Read-Host "Folder to install to (Enter = $def)" }
  $VaultPath = if ($in) { $in } else { $def }
}
if ((Test-Path $VaultPath) -and (Get-ChildItem $VaultPath -Force | Select-Object -First 1)) { throw "This folder is not empty: $VaultPath. Nothing was overwritten. Choose an empty folder or a new name." }
New-Item -ItemType Directory -Force $VaultPath | Out-Null
Copy-Item -Path (Join-Path $Template '*') -Destination $VaultPath -Recurse -Force
Copy-Item -Path (Join-Path $Template '.gitignore') -Destination $VaultPath -Force
$Runner = Join-Path $VaultPath '030_Agents\runner'
Write-Host "  $VaultPath"

# 5) Python packages
Step "Installing Python packages (pip)"
& $py @pyArgs -m pip install --user --disable-pip-version-check -q -r (Join-Path $Here 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw "pip failed. Check the internet connection and run this again." }

# 6) git
if (Have 'git') {
  Step "Starting the change history (git)"
  Push-Location $VaultPath
  git init -q
  git config core.autocrlf false
  git config core.quotepath false
  if (-not (git config user.name)) { git config user.name "Stellabor" ; git config user.email "stellabor@local" }
  git add -A; git commit -q -m "Stellabor installed" | Out-Null
  Pop-Location
}

# 7) Shortcuts
$pyExe = (& $py @pyArgs -c "import sys;print(sys.executable)").Trim()
$pyw = $pyExe -replace 'python\.exe$', 'pythonw.exe'
if (-not (Test-Path $pyw)) { $pyw = $pyExe }
$tray = Join-Path $Runner 'stellabor_tray.pyw'
$ico = Join-Path $Runner 'assets\stellabor.ico'
if (-not $NoShortcut) {
  Step "Creating shortcuts"
  $sh = New-Object -ComObject WScript.Shell
  $targets = @((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Stellabor.lnk'), (Join-Path ([Environment]::GetFolderPath('Programs')) 'Stellabor.lnk'))
  if (Ask "Start Stellabor when Windows starts?") { $targets += (Join-Path ([Environment]::GetFolderPath('Startup')) 'Stellabor.lnk') }
  foreach ($t in $targets) {
    if (Test-Path $t) { if (-not (Ask "A shortcut already exists: $t. Replace it?")) { continue } }
    $l = $sh.CreateShortcut($t); $l.TargetPath = $pyw; $l.Arguments = "`"$tray`""; $l.WorkingDirectory = $Runner; $l.IconLocation = "$ico,0"; $l.Description = "Stellabor research dashboard"; $l.Save()
    Write-Host "  $t"
  }
}

# 8) Start
Write-Host ""
Write-Host "Setup finished." -ForegroundColor Green
Write-Host "Next:"
Write-Host "  1. Stellabor opens in your browser (http://localhost:8765). Choose a password."
Write-Host "  2. Connect Claude: run 'claude auth login' in a terminal, or add your own API key in Stellabor Settings."
Write-Host "  3. Fill in '030_Agents\runner\research_profile.md' with your research fields."
# Another Stellabor (or another program) on the same port would make the new one fail to start
$busy = $false
try { $c = New-Object Net.Sockets.TcpClient('127.0.0.1', 8765); $c.Close(); $busy = $true } catch {}
if ($busy) {
  Write-Host ""
  Write-Host "Port 8765 is already in use, probably by a Stellabor that is still running." -ForegroundColor Yellow
  Write-Host "Quit it first (right-click its tray icon), then start the new one with:"
  Write-Host "  & `"$pyw`" `"$tray`""
} elseif (-not $NoLaunch) { Start-Process -FilePath $pyw -ArgumentList "`"$tray`"" -WorkingDirectory $Runner }
