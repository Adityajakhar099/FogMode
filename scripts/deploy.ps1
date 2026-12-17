# Build and deploy Fog Mode backend to AWS ap-south-1 (avoids OneDrive file locks by building in %TEMP%)
param(
    [string]$AlertEmail = $env:FOGMODE_ALERT_EMAIL,
    [string]$Region = "ap-south-1",
    [string]$StackName = "fogmode"
)

$ErrorActionPreference = "Stop"
if (-not $AlertEmail) {
    $AlertEmail = "ops@example.com"
    Write-Warning "Using placeholder AlertEmail '$AlertEmail'. Pass -AlertEmail or set FOGMODE_ALERT_EMAIL for real ops notifications."
}
$bdir = Join-Path $env:TEMP "fogmode-sam-build"
if (Test-Path $bdir) { Remove-Item -Recurse -Force $bdir }

Write-Host "==> Running pytest..."
.\.venv\Scripts\python.exe -m pytest -q

Write-Host "==> Running frontend unit tests..."
node --test web/tests/helpers.test.js web/tests/api.test.js

Write-Host "==> Building SAM package in $bdir..."
sam build --build-dir $bdir

Write-Host "==> Deploying stack '$StackName' to $Region..."
sam deploy `
    --template-file (Join-Path $bdir "template.yaml") `
    --stack-name $StackName `
    --region $Region `
    --capabilities CAPABILITY_IAM `
    --resolve-s3 `
    --no-confirm-changeset `
    --no-fail-on-empty-changeset `
    --parameter-overrides "AlertEmail=$AlertEmail"
