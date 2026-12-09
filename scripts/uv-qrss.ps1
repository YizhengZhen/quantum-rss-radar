param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $UvArguments
)

$ErrorActionPreference = "Stop"
$env:UV_PROJECT_ENVIRONMENT = Join-Path $HOME ".venvs\qrss"

if (-not $UvArguments -or $UvArguments.Count -eq 0) {
    $UvArguments = @("sync")
}

& uv @UvArguments
exit $LASTEXITCODE
