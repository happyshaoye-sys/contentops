param([int]$Port = 18765)

$ErrorActionPreference = 'Stop'
$serverPath = Join-Path (Split-Path -Parent $PSScriptRoot) 'server.py'
$listener = { Get-NetTCPConnection -State Listen -ErrorAction Stop |
    Where-Object { $_.LocalAddress -eq '127.0.0.1' -and $_.LocalPort -eq $Port } }

try {
    $endpoint = & $listener
    if (-not $endpoint) {
        Write-Host "[OK] no local server is listening on port $Port"
        exit 0
    }
    $serverPid = $endpoint.OwningProcess
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$serverPid"
    if (-not $process.CommandLine) {
        throw "Cannot inspect PID $serverPid. Run the launcher from an administrator terminal."
    }
    $serverArgument = '(?:^|\s)(?:"' + [regex]::Escape($serverPath) + '"|' +
        [regex]::Escape($serverPath) + ')(?:\s|$)'
    if ($process.Name -notin @('python.exe', 'pythonw.exe') -or $process.CommandLine -notmatch $serverArgument) {
        throw "Port $Port belongs to PID $serverPid, which is not this workspace's server."
    }
    if ((& $listener).OwningProcess -ne $serverPid) {
        throw "The server on port $Port changed while checking. Retry the restart."
    }
    Stop-Process -Id $serverPid -ErrorAction Stop
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        if (-not (& $listener)) {
            Write-Host "[OK] stopped PID $serverPid"
            exit 0
        }
        Start-Sleep -Milliseconds 250
    }
    throw "Port $Port is still occupied after stopping PID $serverPid."
} catch {
    Write-Host "[FAIL] $($_.Exception.Message)"
    exit 1
}
