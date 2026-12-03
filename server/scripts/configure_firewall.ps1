$ErrorActionPreference = "Stop"
$RuleName = "Shiguang LostFound HTTPS 8443"
$Port = 8443

$existing = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
if ($existing) {
    Remove-NetFirewallRule -DisplayName $RuleName
}

New-NetFirewallRule `
    -DisplayName $RuleName `
    -Direction Inbound `
    -Protocol TCP `
    -LocalPort $Port `
    -Action Allow `
    -Profile Any `
    -Description "Allow LAN and Router Port-Forwarded HTTPS traffic to Shiguang Lost&Found on port 8443" | Out-Null

Write-Host "[OK] 防火牆規則已建立：$RuleName (TCP $Port Inbound Allow)"
