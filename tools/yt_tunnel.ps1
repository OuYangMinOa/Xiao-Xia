<#
Keeps a reverse SOCKS proxy open on the bot's server so its YouTube downloads
leave through this PC's network: YouTube refuses the server's AWS IP.

The server's .env needs   YT_PROXY=socks5h://127.0.0.1:1080
While this is not running the bot skips songs it has not downloaded yet.

Run once to start it now and at every logon (hidden, reconnects by itself):
    powershell -ExecutionPolicy Bypass -File tools\yt_tunnel.ps1 -Server ubuntu@<server> -KeyFile <key.pem> -Install
Remove it:
    Unregister-ScheduledTask -TaskName 'Xiao-Xia YouTube tunnel'
Log: %LOCALAPPDATA%\yt_tunnel.log
#>
param(
    [Parameter(Mandatory = $true)] [string] $Server,   # ubuntu@<server ip or host name>
    [string] $KeyFile,                                 # private key for the server, if not the default one
    [int]    $Port = 1080,                             # port on the server's 127.0.0.1
    [switch] $Install                                  # register the logon task instead of running
)

$TaskName = 'Xiao-Xia YouTube tunnel'
$Log      = Join-Path $env:LOCALAPPDATA 'yt_tunnel.log'

if ($Install) {
    $argList = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Server $Server -Port $Port"
    if ($KeyFile) { $argList += " -KeyFile `"$((Resolve-Path $KeyFile).Path)`"" }
    $action   = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $argList
    $trigger  = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    "Installed '$TaskName' and started it; log: $Log"
    return
}

$ssh    = Join-Path $env:WINDIR 'System32\OpenSSH\ssh.exe'
$common = @('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
            '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3', '-E', $Log)
if ($KeyFile) { $common += @('-i', $KeyFile) }

while ($true) {
    # A tunnel cut off by sleep or a network change can stay half open on the
    # server and keep the port busy for hours; free it before opening a new one.
    & $ssh @common $Server "fuser -k -n tcp $Port" | Out-Null
    Add-Content $Log "$(Get-Date -Format s) connecting to $Server"
    # -R <port> without a destination: the server gets a SOCKS proxy that exits here
    & $ssh @common -N -o ExitOnForwardFailure=yes -R $Port $Server
    Add-Content $Log "$(Get-Date -Format s) disconnected (exit $LASTEXITCODE), retrying in 15s"
    Start-Sleep -Seconds 15
}
