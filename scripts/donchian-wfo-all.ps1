# Подбор настроек Дончиана по таймфреймам подряд (#donchian-wfo-2026-12-16).
# Запуск: .\scripts\donchian-wfo-all.ps1 -Api $API -Token $TOKEN
#         .\scripts\donchian-wfo-all.ps1 -Api $API -Token $TOKEN -Timeframes "1d,4h"
# Для каждого ТФ запускает /analytics/donchian-wfo?tf=…&refresh=true и опрашивает
# без refresh, пока не будет готово: сервер считает один подбор за раз.
# Итог каждого ТФ сервер пишет в книгу (книга торгует выбором, если ТФ в
# DONCHIAN_WFO_APPLY; D1 выше бумаги — только при accept). Здесь — сводка
# на экране и JSON по каждому ТФ в папке donchian-wfo-<дата-время>.
param(
  [Parameter(Mandatory = $true)][string]$Api,
  [Parameter(Mandatory = $true)][string]$Token,
  [string]$Timeframes = "1w,1d,4h,1h,15m,5m",
  [int]$PollSec = 30
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$headers = @{ "X-Owner-Token" = $Token }
$base = $Api.TrimEnd("/")
$dir = Join-Path (Get-Location) ("donchian-wfo-" + (Get-Date -Format "yyyyMMdd-HHmm"))
New-Item -ItemType Directory -Path $dir -Force | Out-Null

function Get-Wfo([string]$tf, [bool]$refresh) {
  $uri = "$base/analytics/donchian-wfo?tf=$tf&compact=true"
  if ($refresh) { $uri += "&refresh=true" }
  for ($try = 1; $try -le 10; $try++) {
    try {
      return Invoke-RestMethod -Uri $uri -Headers $headers -TimeoutSec 120
    } catch {
      Write-Host ("  нет ответа ({0}) — повтор через {1} с" -f $_.Exception.Message, $PollSec)
      Start-Sleep -Seconds $PollSec
    }
  }
  throw "сервер не отвечает: $uri"
}

foreach ($tf in ($Timeframes -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })) {
  $sw = [Diagnostics.Stopwatch]::StartNew()
  Write-Host ""
  Write-Host "=== $tf ==="
  $r = Get-Wfo $tf $true
  while ($r.status -eq "busy") {
    Write-Host ("  сервер занят: {0} — жду {1} с" -f $r.note, $PollSec)
    Start-Sleep -Seconds $PollSec
    $r = Get-Wfo $tf $true
  }
  while ($r.status -eq "computing") {
    Write-Host ("  {0} · {1} мин" -f $r.progress, [math]::Round($sw.Elapsed.TotalMinutes, 1))
    Start-Sleep -Seconds $PollSec
    $r = Get-Wfo $tf $false
  }
  $json = $r | ConvertTo-Json -Depth 12
  [IO.File]::WriteAllText((Join-Path $dir "$tf.json"), $json, (New-Object Text.UTF8Encoding $false))
  if ($r.status -ne "done") {
    Write-Host ("  ошибка: {0} {1}" -f $r.error, $r.note)
    continue
  }
  foreach ($row in @($r.table)) {
    Write-Host ("  {0,-4} {1,-12} выбор сейчас: {2}" -f $row.group, $row.verdict, $row.selected_now)
    Write-Host ("       вне выборки: {0} сделок, ср. {1}R против случайного входа {2}R; перевес по половинам {3}" -f `
      $row.oos_n, $row.oos_rule_r, $row.oos_control_r, ((@($row.edge_halves) | ForEach-Object { $_ }) -join " / "))
    Write-Host ("       выбор по периодам: {0}" -f $row.per_fold)
    Write-Host ("       правило 07.12: {0}; правило из видео: {1}" -f $row.ref_rule_0712, $row.ref_video)
  }
  Write-Host ("  книга торгует: исходные — {0}; расширение — {1}" -f $r.params_now.base, $r.params_now.ext)
  Write-Host ("  {0} мин" -f [math]::Round($sw.Elapsed.TotalMinutes, 1))
}
Write-Host ""
Write-Host ("Готово: " + $dir)
