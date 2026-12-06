param(
    [Parameter(Mandatory)][string] $Root,
    [Parameter(Mandatory)][string] $Python,
    [Parameter(Mandatory)][int] $Port,
    [Parameter(Mandatory)][int] $BackendPort,
    [ValidateSet('Supervisor','Watchdog')][string] $Action
)
$ErrorActionPreference = 'Stop'
$env:SHOP_MONITOR_HOME = $Root
$env:SHOP_MONITOR_PORT = [string]$Port
$env:SHOP_MONITOR_BACKEND_PORT = [string]$BackendPort
if ($Action -eq 'Supervisor') {
    & $Python -m backend.monitoring supervise
    exit $LASTEXITCODE
}

function Read-MonitorState([string] $Name) {
    try {
        $path = Join-Path $Root "state\$Name"
        if (!(Test-Path -LiteralPath $path) -or (Get-Item -LiteralPath $path).Length -gt 8192) { return $null }
        Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch { return $null }
}

$taskName = 'ShopManagerOS Monitor Supervisor'
$heartbeat = Read-MonitorState 'supervisor.json'
$control = Read-MonitorState 'supervision-control.json'
$now = ([DateTimeOffset]::UtcNow).ToUnixTimeSeconds()
if ($control.maintenance_until -gt $now) { exit 0 }
$task = Get-ScheduledTask -TaskName $taskName
if ($task.State -eq 'Disabled' -or $heartbeat.at -gt ($now - 125)) { exit 0 }
if ($task.State -eq 'Ready') {
    Write-EventLog -LogName Application -Source ShopManagerMonitor -EventId 1002 -EntryType Error -Message 'Monitoring supervisor stopped. Requesting task restart.'
    Start-ScheduledTask -TaskName $taskName
} elseif ($task.State -eq 'Running' -and $heartbeat.pid -gt 0) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$([int]$heartbeat.pid)"
    if ($process -and $process.ExecutablePath -ieq $heartbeat.executable -and $process.CommandLine -match '-m backend\.monitoring supervise' -and
        [Math]::Abs(([DateTimeOffset]$process.CreationDate).ToUnixTimeSeconds() - $heartbeat.started) -lt 20) {
        Write-EventLog -LogName Application -Source ShopManagerMonitor -EventId 1003 -EntryType Error -Message 'Verified monitoring supervisor heartbeat stale. Restarting its task.'
        Stop-ScheduledTask -TaskName $taskName
        Start-ScheduledTask -TaskName $taskName
    } else {
        Write-EventLog -LogName Application -Source ShopManagerMonitor -EventId 1004 -EntryType Error -Message 'Monitoring supervisor heartbeat stale. Process ownership could not be verified.'
    }
}
