[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $Python,
    [Parameter(Mandatory)][string] $PosIdentity,
    [string] $Root = (Join-Path $env:ProgramData 'ShopManagerOS\Monitoring'),
    [ValidateRange(1024, 65535)][int] $Port = 8765,
    [ValidateRange(1024, 65535)][int] $BackendPort = 8000,
    [switch] $ProvisionOfflinePassword
)

$ErrorActionPreference = 'Stop'
$installerIdentity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (!$installerIdentity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run the installer from an elevated PowerShell session.'
}
$repository = Split-Path $PSScriptRoot -Parent
$pythonPath = (Resolve-Path -LiteralPath $Python).ProviderPath
$monitorRoot = [IO.Path]::GetFullPath($Root)
if ($monitorRoot -eq [IO.Path]::GetPathRoot($monitorRoot)) { throw 'Use a dedicated monitoring directory.' }
if ($monitorRoot.Contains('"') -or $pythonPath.Contains('"') -or $repository.Contains('"')) { throw 'Invalid installation path.' }
$taskName = 'ShopManagerOS Monitor Supervisor'
$watchdogName = 'ShopManagerOS Monitor Watchdog'
if (Get-ScheduledTask -TaskName $taskName,$watchdogName -ErrorAction SilentlyContinue) {
    throw 'Monitoring tasks already exist. Use the upgrade procedure in docs/MONITORING.md.'
}
$listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $Port)
try { $listener.Start() } finally { $listener.Stop() }

$volume = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($monitorRoot))
if ($volume.DriveType -ne 'Fixed' -or $volume.AvailableFreeSpace -lt 1GB) {
    throw 'Monitoring requires a local fixed drive with at least 1 GiB free.'
}
$identity = [Security.Principal.NTAccount]::new($PosIdentity)
$posSid = $identity.Translate([Security.Principal.SecurityIdentifier]).Value
if ($posSid -eq 'S-1-5-19') { throw 'Use a dedicated POS identity distinct from LocalService.' }

function Set-MonitorPermission([string] $Path, [string[]] $Entries, [switch] $Protect) {
    $options = @($Path)
    if ($Protect) { $options += '/inheritance:r' }
    $options += '/grant:r'
    $options += $Entries
    & icacls.exe @options | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not set monitoring directory permissions at $Path." }
}

New-Item -ItemType Directory -Path $monitorRoot -Force | Out-Null
if ((Get-Item -LiteralPath $monitorRoot -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'The monitoring directory cannot be a junction or symbolic link.'
}
$runtimeAccess = @('*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F', '*S-1-5-19:(OI)(CI)M')
Set-MonitorPermission $monitorRoot ($runtimeAccess + "*${posSid}:RX") -Protect
foreach ($folder in 'config','state','history','backend-state','logs','logs\backend') {
    $item = Join-Path $monitorRoot $folder
    New-Item -ItemType Directory -Path $item -Force | Out-Null
    if ((Get-Item -LiteralPath $item -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Monitoring subdirectory is a reparse point: $folder"
    }
}
Set-MonitorPermission (Join-Path $monitorRoot 'logs') @("*${posSid}:RX")
Set-MonitorPermission (Join-Path $monitorRoot 'logs\backend') @("*${posSid}:(OI)(CI)M")
Set-MonitorPermission (Join-Path $monitorRoot 'backend-state') @("*${posSid}:(OI)(CI)M")
Set-MonitorPermission (Join-Path $monitorRoot 'config') @("*${posSid}:(OI)(CI)RX")

$adminFile = Join-Path $monitorRoot 'state\administrator.json'
if ($ProvisionOfflinePassword -and !(Test-Path -LiteralPath $adminFile)) {
    $env:SHOP_MONITOR_HOME = $monitorRoot
    Push-Location -LiteralPath $repository
    try {
        & $pythonPath -m backend.monitoring provision
        if ($LASTEXITCODE -ne 0) { throw 'Monitoring administrator provisioning failed.' }
    } finally { Pop-Location }
}
if (![Diagnostics.EventLog]::SourceExists('ShopManagerMonitor')) {
    New-EventLog -LogName Application -Source 'ShopManagerMonitor'
}

$runner = Join-Path $PSScriptRoot 'run-monitor-task.ps1'
$taskProgram = Join-Path $env:ProgramFiles 'ShopManagerOS\MonitorTask'
New-Item -ItemType Directory -Path $taskProgram -Force | Out-Null
if ((Get-Item -LiteralPath $taskProgram -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'The installed task script directory cannot be a reparse point.'
}
Set-MonitorPermission $taskProgram @('*S-1-5-18:(OI)(CI)F','*S-1-5-32-544:(OI)(CI)F') -Protect
$watchdogRunner = Join-Path $taskProgram 'run-monitor-task.ps1'
Copy-Item -LiteralPath $runner -Destination $watchdogRunner -Force
$powerShell = Join-Path $PSHOME 'powershell.exe'
if (!(Test-Path -LiteralPath $powerShell)) { $powerShell = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" }
$common = "-NoProfile -NonInteractive -File `"$runner`" -Root `"$monitorRoot`" -Python `"$pythonPath`" -Port $Port -BackendPort $BackendPort"
$action = New-ScheduledTaskAction -Execute $powerShell -Argument "$common -Action Supervisor" -WorkingDirectory $repository
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$service = New-ScheduledTaskPrincipal -UserId 'NT AUTHORITY\LOCAL SERVICE' -LogonType ServiceAccount -RunLevel Limited
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger (New-ScheduledTaskTrigger -AtStartup) `
    -Settings $settings -Principal $service -Description 'Owns the independent local Shop Manager monitoring process.' | Out-Null
try {
    $watchArguments = "-NoProfile -NonInteractive -File `"$watchdogRunner`" -Root `"$monitorRoot`" -Python `"$pythonPath`" -Port $Port -BackendPort $BackendPort -Action Watchdog"
    $action = New-ScheduledTaskAction -Execute $powerShell -Argument $watchArguments -WorkingDirectory $env:SystemRoot
    $repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
    $watchSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Seconds 30) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    $system = New-ScheduledTaskPrincipal -UserId 'NT AUTHORITY\SYSTEM' -LogonType ServiceAccount
    Register-ScheduledTask -TaskName $watchdogName -Action $action -Trigger @((New-ScheduledTaskTrigger -AtStartup), $repeat) `
        -Settings $watchSettings -Principal $system -Description 'Checks supervision and reports independent failure evidence.' | Out-Null
} catch {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    throw
}
Start-ScheduledTask -TaskName $taskName
Write-Output "Monitor dashboard http://127.0.0.1:$Port/monitor/"
Write-Output "Set SHOP_MONITOR_HOME to $monitorRoot in the POS backend launch environment."
