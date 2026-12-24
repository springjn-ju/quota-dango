param(
    [switch]$Remove,
    [switch]$RunNow,
    [ValidateRange(0, [int]::MaxValue)]
    [int]$Seconds = 0,
    [ValidateRange(0, 1439)]
    [int]$Minutes = 0
)

$ErrorActionPreference = 'Stop'
$taskName = 'CodexQuotaMonitor'

if ($Remove) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    return
}

$pythonConsole = (Get-Command python.exe -ErrorAction Stop).Source
$python = $pythonConsole
$pythonWindowless = Join-Path (Split-Path $python) 'pythonw.exe'
if (Test-Path -LiteralPath $pythonWindowless -PathType Leaf) {
    $python = $pythonWindowless
}

$entry = Join-Path $PSScriptRoot 'monitor.py'
if ($Seconds -gt 0 -and $Minutes -gt 0) {
    throw 'Specify either -Seconds or -Minutes.'
}
if ($Minutes -gt 0) {
    $Seconds = $Minutes * 60
}
if ($Seconds -gt 0) {
    & $pythonConsole $entry interval $Seconds | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not save the collection interval.' }
}

$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $python -Argument ('"{0}" watch' -f $entry) -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$options = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing -and $existing.State -eq 'Running') {
    Stop-ScheduledTask -TaskName $taskName
}
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $options -Description 'Collect and sync ChatGPT and Codex quotas.' -Force | Out-Null
if ($RunNow) {
    Start-ScheduledTask -TaskName $taskName
}
Write-Output "Registered $taskName to start at Windows sign-in for $user."
