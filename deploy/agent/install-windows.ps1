# Install the DBMON agent on Windows as a service through NSSM.
# The enrolment token is the only input. Everything else is a constant here.
param(
  [Parameter(Mandatory = $true, Position = 0)]
  [string]$Token
)

$ErrorActionPreference = "Stop"
$ServerUrl = if ($env:DBMON_AGENT_SERVER_URL) { $env:DBMON_AGENT_SERVER_URL } else { "https://dbmon.example.com" }
$Pin = if ($env:DBMON_AGENT_PIN_SHA256) { $env:DBMON_AGENT_PIN_SHA256 } else { "" }
$ServiceName = "DBMONAgent"
$InstallDir = "C:\Program Files\DBMON Agent"
$DataDir = "C:\ProgramData\DBMON"
$TokenFile = Join-Path $DataDir "agent.token"
$Python = if ($env:DBMON_PYTHON) { $env:DBMON_PYTHON } else { "C:\DBMON\venv\Scripts\python.exe" }
$Nssm = if ($env:NSSM_PATH) { $env:NSSM_PATH } else { "C:\DBMON\nssm.exe" }

if (-not $Token.StartsWith("dbmon_pair_")) {
  throw "The token does not look like a DBMON enrolment token."
}
if (-not (Test-Path $Python)) { throw "Python was not found at $Python. Install DBMON first." }
if (-not (Test-Path $Nssm)) { throw "NSSM was not found at $Nssm. Install NSSM first." }
if (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue) {
  throw "The service $ServiceName already exists. Run the uninstall script first."
}

New-Item -ItemType Directory -Force -Path $InstallDir, $DataDir | Out-Null
# The token file has a 0600-like ACL: only SYSTEM and the service account read it.
Set-Content -Path $TokenFile -Value $Token -NoNewline -Encoding ascii
icacls $TokenFile /inheritance:r | Out-Null
icacls $TokenFile /grant:r "SYSTEM:(R)" | Out-Null
icacls $TokenFile /grant:r "Administrators:(F)" | Out-Null

$env:DBMON_AGENT_SERVER_URL = $ServerUrl
$env:DBMON_AGENT_TOKEN_FILE = $TokenFile
$env:DBMON_AGENT_PIN_SHA256 = $Pin
$env:DBMON_AGENT_INTERVAL_SECONDS = "60"
$env:DBMON_WORKDIR = Join-Path $DataDir "work"
$env:DBMON_LOG_DIR = Join-Path $DataDir "logs"

& $Nssm install $ServiceName $Python "-m app.cli agent run"
& $Nssm set $ServiceName AppDirectory $InstallDir
& $Nssm set $ServiceName AppEnvironmentExtra `
  "DBMON_AGENT_SERVER_URL=$ServerUrl" `
  "DBMON_AGENT_TOKEN_FILE=$TokenFile" `
  "DBMON_AGENT_PIN_SHA256=$Pin" `
  "DBMON_AGENT_INTERVAL_SECONDS=60" `
  "DBMON_WORKDIR=$(Join-Path $DataDir 'work')" `
  "DBMON_LOG_DIR=$(Join-Path $DataDir 'logs')"
& $Nssm set $ServiceName Start SERVICE_AUTO_START
& $Nssm set $ServiceName AppStdout (Join-Path $DataDir "agent.log")
& $Nssm set $ServiceName AppStderr (Join-Path $DataDir "agent.log")
& $Nssm set $ServiceName AppRotateFiles 1
& $Nssm set $ServiceName AppExit Default Restart
& $Nssm set $ServiceName AppRestartDelay 30000
Start-Service $ServiceName

Write-Host "DBMON agent installed as service $ServiceName."
Write-Host "It polls $ServerUrl over outbound HTTPS only."
Write-Host "The secret is in $TokenFile with an ACL for SYSTEM and Administrators."
Write-Host "Check it with: Get-Service $ServiceName"
