# Подбор настроек Дончиана по таймфреймам подряд (#donchian-wfo-2026-12-16).
# Запуск: .\scripts\donchian-wfo-all.ps1 -Api $API -Token $TOKEN
#         .\scripts\donchian-wfo-all.ps1 -Api $API -Token $TOKEN -Timeframes "1d,4h"
#         .\scripts\donchian-wfo-all.ps1 -Api $API -Token $TOKEN -SaveOnly
# Без -SaveOnly: для каждого ТФ запускает /analytics/donchian-wfo?tf=…&refresh=true
# и опрашивает без refresh, пока не будет готово (сервер считает один подбор за раз).
# -SaveOnly: ничего не пересчитывает — забирает готовые итоги. Запускать, когда
# сервер не считает подбор: пока идёт прогон одного ТФ, итоги других он не отдаёт.
# Итог сервер пишет в книгу (книга торгует выбором, если ТФ в DONCHIAN_WFO_APPLY;
# D1 выше бумаги — только при accept). Здесь — сводка на экране и полный JSON
# сервера по каждому ТФ в папке donchian-wfo-<дата-время>.
# 16.12: ответ читается как UTF-8 — PowerShell 5.1 читал его как Latin-1, и
# русские строки сервера превращались в «Ð¿Ð¾Ð´Ð±Ð¾Ñ». Вечер 16.12: лонг и шорт —
# раздельно, у каждой стороны свой вердикт, пороги — по таймфрейму.
param(
  [Parameter(Mandatory = $true)][string]$Api,
  [Parameter(Mandatory = $true)][string]$Token,
  [string]$Timeframes = "1w,1d,4h,1h,15m,5m",
  [int]$PollSec = 30,
  [switch]$SaveOnly
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$headers = @{ "X-Owner-Token" = $Token }
$base = $Api.TrimEnd("/")
$dir = Join-Path (Get-Location) ("donchian-wfo-" + (Get-Date -Format "yyyyMMdd-HHmm"))
New-Item -ItemType Directory -Path $dir -Force | Out-Null

$PARTS = @{ both = "обе стороны"; long = "лонг"; short = "шорт" }

function Get-Raw([string]$uri) {
  for ($try = 1; $try -le 10; $try++) {
    try {
      $resp = Invoke-WebRequest -Uri $uri -Headers $headers -UseBasicParsing -TimeoutSec 300
      return [Text.Encoding]::UTF8.GetString($resp.RawContentStream.ToArray())
    } catch {
      Write-Host ("  нет ответа ({0}) — повтор через {1} с" -f $_.Exception.Message, $PollSec)
      Start-Sleep -Seconds $PollSec
    }
  }
  throw "сервер не отвечает: $uri"
}

function Get-Wfo([string]$tf, [bool]$refresh, [bool]$compact) {
  $uri = "$base/analytics/donchian-wfo?tf=$tf"
  if ($compact) { $uri += "&compact=true" }
  if ($refresh) { $uri += "&refresh=true" }
  $text = Get-Raw $uri
  return @{ text = $text; data = ($text | ConvertFrom-Json) }
}

function Fmt($v) {
  if ($null -eq $v) { return "—" }
  return ("{0:0.000}" -f [double]$v)
}

function Halves($h) {
  if ($null -eq $h) { return "—" }
  return ((@($h) | ForEach-Object { Fmt $_ }) -join " / ")
}

function Why($verdict, $checks) {
  # почему не accept: невыполненные условия (с порогами ТФ) или нехватка данных
  $th = $checks.thresholds
  if ($verdict -eq "insufficient") {
    $mt = if ($th) { $th.min_trades } else { 150 }
    $ms = if ($th) { $th.min_symbols } else { 10 }
    return ("мало данных: {0} сделок, {1} монет (нужно ≥ {2} и ≥ {3})" -f $checks.rule_trades, $checks.symbols, $mt, $ms)
  }
  if ($null -eq $checks -or $null -eq $checks.conditions) { return "" }
  $edge = if ($th) { $th.min_edge_r } else { 0.2 }
  $share = if ($th) { [int]([double]$th.min_pos_share * 100) } else { 60 }
  $names = @{
    edge_both_halves          = ("перевес над случайным входом ≥ {0}R в обеих половинах" -f $edge)
    rule_positive_both_halves = "средний R > 0 в обеих половинах"
    symbols_positive_share    = ("≥ {0}% монет в плюсе" -f $share)
    neighbors                 = "соседние каналы выше случайного входа"
  }
  $failed = @($checks.conditions.PSObject.Properties | Where-Object { -not $_.Value } | ForEach-Object { $names[$_.Name] })
  if ($failed.Count -eq 0) { return "все условия выполнены" }
  return ("не выполнено: " + ($failed -join "; "))
}

function Neighbors($checks) {
  if ($null -eq $checks -or $null -eq $checks.neighbors_above_control) { return "—" }
  $parts = @($checks.neighbors_above_control.PSObject.Properties | ForEach-Object {
    if ($_.Value) { "{0} да" -f $_.Name } else { "{0} нет" -f $_.Name }
  })
  return ($parts -join ", ")
}

function Show-Wfo($res) {
  foreach ($gname in @("base", "ext")) {
    $g = $res.groups.$gname
    if ($null -eq $g) { continue }
    $label = if ($gname -eq "base") { "исходные" } else { "расширение" }
    Write-Host ("  [{0}] случайных входов на сделку: {1}" -f $label, $g.controls_per_trade)
    foreach ($sd in @("long", "short")) {
      $x = $g.sides.$sd
      if ($null -eq $x) { continue }
      Write-Host ("   {0}: {1} — {2}" -f $PARTS[$sd], $x.verdict, (Why $x.verdict $x.checks))
      Write-Host ("     вне выборки: {0} сделок, ср. {1}R, случайный вход {2}R; перевес по половинам {3}; соседи: {4}" -f `
        $x.oos.n, (Fmt $x.oos.rule_r), (Fmt $x.oos.control_r), (Halves $x.checks.rule_minus_control_halves), (Neighbors $x.checks))
      foreach ($f in @($x.per_fold | Where-Object { $_ })) {
        Write-Host ("     {0} … {1}: {2} (в выборке {3}R, {4}) → вне выборки {5}R ({6}) против {7}R" -f `
          $f.from, $f.to, $f.selected, (Fmt $f.in_sample.avg_r), $f.in_sample.n, (Fmt $f.oos.avg_r), $f.oos.n, (Fmt $f.oos.control_avg_r))
      }
      Write-Host ("     выбор сейчас: {0} (в выборке {1}R, {2} сделок)" -f $x.selected, (Fmt $x.selected_in_sample.avg_r), $x.selected_in_sample.n)
    }
    foreach ($name in @("rule_0712", "video")) {
      $r = $g.refs.$name
      if ($null -eq $r) { continue }
      $title = if ($name -eq "video") { "правило из видео" } else { "правило 07.12" }
      foreach ($part in @("both", "long", "short")) {
        $x = $r.$part
        if ($null -eq $x) { continue }
        $v = $x.verdict
        Write-Host ("   {0}, {1}: {2}, ср. {3}R против {4}R ({5} сделок, вся история) — {6}" -f `
          $title, $PARTS[$part], $v.verdict, (Fmt $x.rule_r), (Fmt $x.control_r), $x.n, (Why $v.verdict $v.checks))
      }
    }
    foreach ($sd in @("long", "short")) {
      $pk = $res.params_now.$gname.$sd
      $txt = if ($pk) { $pk } else { "правило 07.12" }
      Write-Host ("   книга торгует, {0}: {1}" -f $PARTS[$sd], $txt)
    }
  }
}

foreach ($tf in ($Timeframes -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })) {
  $sw = [Diagnostics.Stopwatch]::StartNew()
  Write-Host ""
  Write-Host "=== $tf ==="
  if (-not $SaveOnly) {
    $r = (Get-Wfo $tf $true $true).data
    while ($r.status -eq "busy") {
      Write-Host ("  сервер занят: {0} — жду {1} с" -f $r.note, $PollSec)
      Start-Sleep -Seconds $PollSec
      $r = (Get-Wfo $tf $true $true).data
    }
    while ($r.status -eq "computing") {
      Write-Host ("  {0} · {1} мин" -f $r.progress, [math]::Round($sw.Elapsed.TotalMinutes, 1))
      Start-Sleep -Seconds $PollSec
      $r = (Get-Wfo $tf $false $true).data
    }
    if ($r.status -ne "done") {
      Write-Host ("  ошибка: {0} {1}" -f $r.error, $r.note)
      continue
    }
  }
  $full = Get-Wfo $tf $false $false
  $d = $full.data
  if ($d.status -eq "busy") {
    Write-Host ("  сервер считает подбор {0} — готовые итоги отдаст после него; повтори -SaveOnly позже" -f $d.running_tf)
    continue
  }
  if ($d.status -eq "computing") {
    Write-Host "  готового итога не было — сервер начал подбор этого ТФ; дождись и повтори"
    continue
  }
  [IO.File]::WriteAllText((Join-Path $dir "$tf.json"), $full.text, (New-Object Text.UTF8Encoding $false))
  if ($d.status -ne "done") {
    Write-Host ("  ошибка: {0} {1}" -f $d.error, $d.note)
    continue
  }
  Show-Wfo $d
  Write-Host ("  {0} мин" -f [math]::Round($sw.Elapsed.TotalMinutes, 1))
}
Write-Host ""
Write-Host ("Готово: " + $dir)
