$ErrorActionPreference = 'Continue'
$OutputEncoding = [System.Text.UTF8Encoding]::new()
Set-Location 'C:\Users\jroyp\Dropbox\Claude Folder\analyst-days'
$status = '.\backfill-run-2026-11-14.status.txt'
"START $(Get-Date -Format o)" | Out-File -Encoding utf8 $status
$prompt = Get-Content -Raw '.\backfill-prompt-2026-11-14.md'
$prompt | & 'C:\Users\jroyp\.local\bin\claude.exe' -p --dangerously-skip-permissions 1> '.\backfill-run-2026-11-14.out.txt' 2> '.\backfill-run-2026-11-14.err.txt'
"DONE exit=$LASTEXITCODE $(Get-Date -Format o)" | Out-File -Encoding utf8 -Append $status
