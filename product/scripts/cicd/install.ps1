[CmdletBinding()]
param([string]$Server = 'fradmin@192.168.1.57')
$ErrorActionPreference = 'Stop'
if ($Server -notmatch '^[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+$') { throw 'Use a destination such as fradmin@192.168.1.57.' }
$setupPath = Join-Path $PSScriptRoot 'setup-server.sh'
$deployerPath = Join-Path $PSScriptRoot 'deploy.py'
foreach ($requiredPath in @($setupPath, $deployerPath)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) { throw "File not found: $requiredPath" }
}
foreach ($program in @('ssh', 'scp')) {
    if (-not (Get-Command $program -ErrorAction SilentlyContinue)) { throw "Required program not found: $program" }
}
Write-Host 'Uploading the deployment service installer. Enter the SSH password when requested.'
& scp -o StrictHostKeyChecking=yes $setupPath $deployerPath "${Server}:./"
if ($LASTEXITCODE -ne 0) { throw 'Upload failed. The server setup was not started.' }
Write-Host 'Opening server setup. Enter the SSH and sudo passwords in this terminal.'
$remoteCommand = 'sudo bash "$HOME/setup-server.sh" "$HOME/deploy.py" /home/fradmin/formreader-product'
& ssh -t -o StrictHostKeyChecking=yes $Server $remoteCommand
if ($LASTEXITCODE -ne 0) { throw 'Server setup did not complete. Review the server output above.' }
