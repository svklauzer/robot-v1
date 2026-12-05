# Снимок ответов API для проверки фронтенда (#ui-snapshot-2026-12-05).
# Запуск: .\ui-snapshot.ps1 -Api $API -Token $TOKEN
# Ничего не меняет: только GET-запросы, которые делают страницы дашборда.
param(
  [Parameter(Mandatory = $true)][string]$Api,
  [Parameter(Mandatory = $true)][string]$Token
)
$ErrorActionPreference = "Continue"
$dir = Join-Path (Get-Location) ("ui-snapshot-" + (Get-Date -Format "yyyyMMdd-HHmm"))
New-Item -ItemType Directory -Path $dir -Force | Out-Null
$endpoints = @(
  "/analytics/daily-quality-report?hours=24",
  "/analytics/depth-coverage?limit=200",
  "/analytics/expectancy",
  "/analytics/outcome-root-cause?reason=failed_setup_exit&limit=500",
  "/analytics/reason-breakdown?limit=500",
  "/analytics/signal-quality",
  "/analytics/summary",
  "/analytics/symbol-performance?lookback=12",
  "/analytics/validation-gates",
  "/analytics/entry-drift?limit=500",
  "/analytics/mfe-mae?limit=500",
  "/bot/state",
  "/funding-arb/economics?window_hours=168",
  "/funding-arb/opportunities?limit=50",
  "/funding-arb/positions?limit=50",
  "/funding-arb/summary",
  "/grid/state",
  "/grid/v2/state",
  "/intelligence/events?limit=80",
  "/intelligence/funnel?limit=120",
  "/intelligence/scan",
  "/live/preflight",
  "/live/state",
  "/ml/outcomes/stats",
  "/ml/shadow-report",
  "/ml/status",
  "/ml/exit-replay?profile=trend&limit=2000",
  "/orderbook/compare",
  "/orderbook/state",
  "/orderbook/volume-profile?symbol=BTC/USDT&timeframe=1h&limit=1000&bins=50",
  "/payments/plans",
  "/payments/revenue?window_days=30",
  "/payments?limit=100",
  "/positions",
  "/signals?limit=100&offset=0",
  "/subscribers?limit=50&offset=0&status=all&plan=all&trial=all",
  "/system/capital-envelopes",
  "/system/config-effective",
  "/system/exchange-diagnostics-all",
  "/system/health",
  "/system/readiness",
  "/system/egress-history?hours=24",
  "/reports/summary?hours=24",
  "/venues/cross-arb",
  "/venues/health",
  "/venues/compare/history?days=3"
)
$index = @()
foreach ($ep in $endpoints) {
  $name = ($ep -replace "^/", "" -replace "[/?&=:]", "_")
  $file = Join-Path $dir ($name + ".json")
  $sw = [Diagnostics.Stopwatch]::StartNew()
  try {
    $r = Invoke-WebRequest -Uri ($Api.TrimEnd("/") + $ep) -Headers @{ "X-Owner-Token" = $Token } -UseBasicParsing -TimeoutSec 120
    [IO.File]::WriteAllText($file, $r.Content, (New-Object Text.UTF8Encoding $false))
    $status = [int]$r.StatusCode
  } catch {
    $status = if ($_.Exception.Response) { [int]$_.Exception.Response.StatusCode } else { 0 }
    [IO.File]::WriteAllText($file, ("{""error"": " + ($_.Exception.Message | ConvertTo-Json) + "}"), (New-Object Text.UTF8Encoding $false))
  }
  $sw.Stop()
  $index += [pscustomobject]@{ endpoint = $ep; status = $status; ms = $sw.ElapsedMilliseconds; file = ($name + ".json") }
  Write-Host ("{0,4} {1,6} ms  {2}" -f $status, $sw.ElapsedMilliseconds, $ep)
}
$index | ConvertTo-Json | Out-File -FilePath (Join-Path $dir "_index.json") -Encoding utf8
$zip = $dir + ".zip"
Compress-Archive -Path (Join-Path $dir "*") -DestinationPath $zip -Force
Write-Host ""
Write-Host ("Готово: " + $zip)
