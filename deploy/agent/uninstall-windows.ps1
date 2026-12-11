# Remove the DBMON agent service, its secret and its folders.
$ErrorActionPreference = "Stop"
$ServiceName = "DBMONAgent"
$DataDir = "C:\ProgramData\DBMON"
$InstallDir = "C:\Program Files\DBMON Agent"
$Nssm = if ($env:NSSM_PATH) { $env:NSSM_PATH } else { "C:\DBMON\nssm.exe" }

if (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue) {
  Stop-Service $ServiceName -Force -ErrorAction SilentlyContinue
  if (Test-Path $Nssm) {
    & $Nssm remove $ServiceName confirm
  } else {
    sc.exe delete $ServiceName | Out-Null
  }
}

Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $DataDir, $InstallDir
Write-Host "DBMON agent removed. Revoke it in the panel too, so its old secret is refused."
