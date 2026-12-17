# Build and deploy Fog Mode backend to AWS ap-south-1 (avoids OneDrive file locks by building in %TEMP%)
param(
    [string]$AlertEmail = "adityajakhar182@gmail.com",
    [string]$Region = "ap-south-1",
    [string]$StackName = "fogmode"
)

$ErrorActionPreference = "Stop"
$bdir = Join-Path $env:TEMP "fogmode-sam-build"
if (Test-Path $bdir) { Remove-Item -Recurse -Force $bdir }

Write-Host "==> Running pytest..."
.\.venv\Scripts\python.exe -m pytest -q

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
