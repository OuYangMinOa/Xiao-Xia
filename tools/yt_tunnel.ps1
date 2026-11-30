<#
Keeps a reverse SOCKS proxy open on the bot's server so its YouTube downloads
leave through this PC's network: YouTube refuses the server's AWS IP.

The server's .env needs   YT_PROXY=socks5h://127.0.0.1:1080
While this is not running the bot skips songs it has not downloaded yet.

The proxy must only listen on the server's 127.0.0.1, otherwise anyone who can
reach that port gets into this PC's network. The server's sshd therefore needs
GatewayPorts no (the default) or clientspecified; with GatewayPorts yes every
forward listens on all interfaces, and this script shuts the tunnel down.

Run once to start it now and at every logon (hidden, reconnects by itself):
    powershell -ExecutionPolicy Bypass -File tools\yt_tunnel.ps1 -Server ubuntu@<server> -KeyFile <key.pem> -Install
Stop it and remove it:
    powershell -ExecutionPolicy Bypass -File tools\yt_tunnel.ps1 -Server x -Uninstall
Logs: %LOCALAPPDATA%\yt_tunnel.log (events), yt_tunnel_ssh.log (ssh's own messages)
#>
param(
    [Parameter(Mandatory = $true)] [string] $Server,   # ubuntu@<server ip or host name>
    [string] $KeyFile,                                 # private key for the server, if not the default one
    [int]    $Port = 1080,                             # port on the server's 127.0.0.1
    [switch] $Install,                                 # register the logon task and start it
    [switch] $Uninstall                                # stop the tunnel and remove the task
)

$TaskName = 'Xiao-Xia YouTube tunnel'
$Log      = Join-Path $env:LOCALAPPDATA 'yt_tunnel.log'
$SshLog   = Join-Path $env:LOCALAPPDATA 'yt_tunnel_ssh.log'   # ssh keeps this one locked while connected
$ssh      = Join-Path $env:WINDIR 'System32\OpenSSH\ssh.exe'

function Stop-Tunnel {
    Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" |
        Where-Object { $_.CommandLine -like "*-R 127.0.0.1:$Port *" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -Confirm:$false }
}

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    Stop-Tunnel   # stopping the task leaves its ssh running
    "Removed '$TaskName'"
    return
}

if ($Install) {
    # conhost --headless runs it with no window at all; with Windows Terminal as the
    # default terminal, powershell -WindowStyle Hidden still opens a tab, and closing
    # that tab kills the tunnel
    $argList = "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Server $Server -Port $Port"
    if ($KeyFile) { $argList += " -KeyFile `"$((Resolve-Path $KeyFile).Path)`"" }
    $action   = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument $argList
    $trigger  = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    "Installed '$TaskName' and started it; log: $Log"
    return
}

function Write-Log($text) { Add-Content $Log "$(Get-Date -Format s) $text" }

function Quote($arg) { if ($arg -match '\s') { "`"$arg`"" } else { $arg } }

$base = @('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15')
if ($KeyFile) { $base += @('-i', $KeyFile) }

while ($true) {
    # A tunnel cut off by sleep or a network change can stay half open on the
    # server and keep the port busy for hours; free it before opening a new one.
    & $ssh @base $Server "fuser -k -n tcp $Port" 2>$null | Out-Null

    Write-Log "connecting to $Server"
    # -R <addr>:<port> without a destination: the server gets a SOCKS proxy that exits here
    $tunnelArgs = $base + @('-N', '-o', 'ExitOnForwardFailure=yes', '-o', 'ServerAliveInterval=15',
                            '-o', 'ServerAliveCountMax=3', '-E', $SshLog, '-R', "127.0.0.1:$Port", $Server)
    $tunnel = Start-Process $ssh -ArgumentList ($tunnelArgs | ForEach-Object { Quote $_ }) -NoNewWindow -PassThru
    $null = $tunnel.Handle   # keeps ExitCode readable after the process ends

    Start-Sleep -Seconds 10
    if (-not $tunnel.HasExited) {
        $listening = & $ssh @base $Server "ss -Hltn 'sport = :$Port' | awk '{print `$4}'" 2>$null
        $exposed   = @($listening | Where-Object { $_ -and $_ -notlike '127.0.0.1:*' })
        if ($exposed.Count -gt 0) {
            Stop-Process -Id $tunnel.Id -Force -Confirm:$false
            Write-Log "STOPPED: the server listens on $($exposed -join ', ') instead of 127.0.0.1 (GatewayPorts yes in sshd_config?)"
            exit 1
        }
        Write-Log "connected, the server listens on $($listening -join ', ')"
    }

    $tunnel.WaitForExit()
    Write-Log "disconnected (ssh exit $($tunnel.ExitCode)), retrying in 15s"
    Start-Sleep -Seconds 15
}
