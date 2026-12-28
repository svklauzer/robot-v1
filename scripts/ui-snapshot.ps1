# Снимок ответов API для проверки фронтенда (#ui-snapshot-2026-12-05).
# Запуск: .\ui-snapshot.ps1 -Api $API -Token $TOKEN
# Ничего не меняет: только GET-запросы, которые делают страницы дашборда.
# (#bury-cascade-2026-12-28) Список — ровно то, что зовут оставшиеся страницы:
# Обзор, Дончиан, Здоровье, Конфигурация, Клиенты, Платежи, Отчёты.
param(
  [Parameter(Mandatory = $true)][string]$Api,
  [Parameter(Mandatory = $true)][string]$Token
)
$ErrorActionPreference = "Continue"
$dir = Join-Path (Get-Location) ("ui-snapshot-" + (Get-Date -Format "yyyyMMdd-HHmm"))
New-Item -ItemType Directory -Path $dir -Force | Out-Null
$endpoints = @(
  "/donchian/books",
  "/donchian/state?tf=1d",
  "/donchian/state?tf=4h",
  "/donchian/state?tf=1h",
  "/donchian/live?tf=1d",
  "/donchian/live?tf=4h",
  "/donchian/live?tf=1h",
  "/live/preflight",
  "/live/state",
  "/payments/plans",
  "/payments/revenue?window_days=30",
  "/payments?limit=100",
  "/reports/summary?hours=24",
  "/subscribers?limit=50&offset=0&status=all&plan=all&trial=all",
  "/system/capital-envelopes",
  "/system/config-effective",
  "/system/egress-history?hours=24",
  "/system/exchange-diagnostics-all",
  "/system/health",
  "/system/readiness"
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
