param(
    [string]$AdminUser = "demo-admin",
    [string]$AdminPass = "DemoAdmin2026!",
    [switch]$Sepolia
)

& "$PSScriptRoot/start_desktop.ps1" -Sepolia:$Sepolia -AdminUser $AdminUser -AdminPass $AdminPass
exit $LASTEXITCODE
