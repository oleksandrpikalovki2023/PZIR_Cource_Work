<#
.SYNOPSIS
  Starts a local Mosquitto MQTT broker for the course project.

.EXAMPLE
  .\scripts\start_broker.ps1
  .\scripts\start_broker.ps1 -MosquittoDir "D:\Mosquitto" -Port 1883

Run PowerShell as Administrator so the script can open the firewall port
and stop the Windows "mosquitto" service if it is running.
#>
param(
    [string]$MosquittoDir,
    [int]$Port = 1883,
    [switch]$NoFirewall
)

$ErrorActionPreference = 'Stop'

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return ([Security.Principal.WindowsPrincipal]$id).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
}

# 1. Find mosquitto.exe
$exe = $null
$dirs = @($MosquittoDir, 'D:\Mosquitto', 'C:\Program Files\mosquitto',
          'C:\Program Files (x86)\mosquitto') | Where-Object { $_ }
foreach ($d in $dirs) {
    $p = Join-Path $d 'mosquitto.exe'
    if (Test-Path $p) { $exe = $p; break }
}
if (-not $exe) {
    $cmd = Get-Command mosquitto -ErrorAction SilentlyContinue
    if ($cmd) { $exe = $cmd.Source }
}
if (-not $exe) {
    Write-Error "mosquitto.exe not found. Use: -MosquittoDir 'D:\Mosquitto'"
}
Write-Host "[+] Mosquitto: $exe"

# 2. Config next to the script
$conf = Join-Path $PSScriptRoot 'mosquitto.conf'
$lines = @(
    "listener $Port 0.0.0.0",
    "allow_anonymous true",
    "persistence false",
    "log_type error",
    "log_type warning",
    "log_type notice",
    "log_type information"
)
Set-Content -Path $conf -Value $lines -Encoding ascii
Write-Host "[+] Config: $conf"

# 3. The Windows service may hold the port
$svc = Get-Service -Name mosquitto -ErrorAction SilentlyContinue
if ($svc -and $svc.Status -eq 'Running') {
    if (Test-Admin) {
        Write-Host "[!] Stopping Windows service 'mosquitto' (to avoid two brokers)"
        Stop-Service mosquitto
    }
    else {
        Write-Error "Windows service 'mosquitto' is running. Run this script as Administrator."
    }
}

# 4. Check that the port is free
$busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    $proc = Get-Process -Id $busy[0].OwningProcess -ErrorAction SilentlyContinue
    Write-Error "Port $Port is already used by '$($proc.ProcessName)' (PID $($busy[0].OwningProcess))."
}

# 5. Firewall rule
if (-not $NoFirewall) {
    $ruleName = "MQTT $Port"
    if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
        if (Test-Admin) {
            New-NetFirewallRule -DisplayName $ruleName -Direction Inbound `
                -Protocol TCP -LocalPort $Port -Action Allow -Profile Private | Out-Null
            Write-Host "[+] Firewall: port $Port opened (Private profile)"
        }
        else {
            Write-Warning "No firewall rule and not running as Administrator. ESP32 may fail to connect."
        }
    }
}

# 6. Show local IP addresses
Write-Host "[+] Broker addresses (use one in MQTT_BROKER_URI):"
Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
    ForEach-Object { Write-Host ("      mqtt://{0}:{1}   ({2})" -f $_.IPAddress, $Port, $_.InterfaceAlias) }

# 7. Run the broker
Write-Host "[+] Starting broker. Press Ctrl+C to stop."
& $exe -c $conf -v