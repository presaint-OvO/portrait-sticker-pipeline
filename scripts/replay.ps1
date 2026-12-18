[CmdletBinding()]
param([Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_-]{0,35}$')][string]$Batch,
      [switch]$Run, [ValidateRange(1,32)][int]$Reviewers=8)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath (Split-Path $PSScriptRoot -Parent)
$env:PYTHONUTF8='1'
$root=(Resolve-Path -LiteralPath 'test/handoff8').Path
$meta=Get-Content -LiteralPath (Join-Path $root 'results.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$paths=foreach ($c in $meta.cards) {
    $file=Join-Path $root $c.original
    $pidKey=$c.pid
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $meta.batch.people.$pidKey) { throw "Input changed" }
    $file
}
if ((Get-FileHash -LiteralPath 'sticker-pipeline/prompts/installed.json').Hash -ne (Get-FileHash -LiteralPath (Join-Path $root 'installed.json')).Hash) {throw "Installed prompts differ from handoff8"}
if ((Get-FileHash -LiteralPath 'sticker-pipeline/review-lock.json').Hash -ne (Get-FileHash -LiteralPath (Join-Path $root 'review-lock.json')).Hash) {throw "Installed review snapshot differs from handoff8"}
& .\pipeline.cmd create $Batch --files @paths
if ($LASTEXITCODE) { throw "Batch was not created" }
if ($Run) {
    [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() | Set-Content -Encoding ascii -LiteralPath "sticker-pipeline/runs/$Batch/launch-ms.txt"
    & .\pipeline.cmd run $Batch --reviewers $Reviewers
    exit $LASTEXITCODE
}
