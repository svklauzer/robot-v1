# Проба клеток Дончиана: лонги M15/M5 с ранним безубытком (#donchian-probe-2026-12-17).
# Запуск: .\scripts\donchian-probe.ps1 -Api $API -Token $TOKEN
#         .\scripts\donchian-probe.ps1 -Api $API -Token $TOKEN -Timeframes "4h,1h"
#         .\scripts\donchian-probe.ps1 -Api $API -Token $TOKEN -Timeframes "1d,4h,1h" -Preset late
#         .\scripts\donchian-probe.ps1 -Api $API -Token $TOKEN -Cells "n20.at05_10_12_06.ema0.adx0.chop0"
# Набор late (#donchian-late-tighten-2026-12-28): выход по каналу, а с +3R — канал выхода
# теснее (cx30_08 и соседи) или трейлинг 1.0 ATR (ca30_10); правило решения — в коде пробы.
# Для каждого ТФ запускает /analytics/donchian-probe?tf=…&side=…&refresh=true и опрашивает
# без refresh, пока не будет готово. Сервер считает одну пробу за раз и не во время
# подбора donchian-wfo — тогда скрипт ждёт. Без -Cells — набор be05, заданный в коде
# до замера: вход {канал 20 без фильтров; канал 55 + EMA200 + ADX20 + CHOP40} × выход
# {канал; at10_15_15_08; at05_10_12_06 — безубыток на +0.5R, трейлинг с +1R}.
# В книги ничего не пишется. Итог — сводка на экране и полный JSON сервера по каждому
# ТФ в папке donchian-probe-<дата-время>.
param(
  [Parameter(Mandatory = $true)][string]$Api,
  [Parameter(Mandatory = $true)][string]$Token,
  [string]$Timeframes = "15m,5m",
  [string]$Side = "long",
  [string]$Cells = "",
  [string]$Preset = "",
  [int]$PollSec = 30
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$headers = @{ "X-Owner-Token" = $Token }
$base = $Api.TrimEnd("/")
$dir = Join-Path (Get-Location) ("donchian-probe-" + (Get-Date -Format "yyyyMMdd-HHmm"))
New-Item -ItemType Directory -Path $dir -Force | Out-Null

$PARTS = @{ both = "обе стороны"; long = "лонг"; short = "шорт" }
$WHY = @{ stop = "стоп"; be = "безубыток"; trail = "трейлинг"; reverse = "обратный пробой"; channel = "канал"; tight = "сжатый канал"; time = "время" }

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

function Get-Probe([string]$tf, [bool]$refresh, [bool]$compact) {
  $uri = "$base/analytics/donchian-probe?tf=$tf&side=$Side"
  if ($Cells) { $uri += "&cells=" + [Uri]::EscapeDataString($Cells) }
  elseif ($Preset) { $uri += "&preset=" + [Uri]::EscapeDataString($Preset) }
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

function Shares($o, $names) {
  if ($null -eq $o) { return "—" }
  return ((@($o.PSObject.Properties) | ForEach-Object {
        $n = $_.Name
        if ($names -and $names.ContainsKey($n)) { $n = $names[$n] }
        "{0} {1:0}%" -f $n, ([double]$_.Value * 100)
      }) -join ", ")
}

function Show-Probe($res) {
  foreach ($gname in @("base", "ext")) {
    $g = $res.groups.$gname
    if ($null -eq $g) { continue }
    $label = if ($gname -eq "base") { "исходные монеты" } else { "расширение" }
    Write-Host ("  [{0}] монет: {1}, случайных входов на сделку: {2}" -f $label, @($g.symbols).Count, $g.controls_per_trade)
    foreach ($cp in @($g.cells.PSObject.Properties)) {
      foreach ($sp in @($cp.Value.sides.PSObject.Properties)) {
        $x = $sp.Value
        $ch = $x.checks
        Write-Host ("   {0} · {1}: {2} — сделок {3}, в среднем {4}R, случайный вход {5}R; перевес по половинам {6}; монет в плюсе {7}" -f `
            $cp.Name, $PARTS[$sp.Name], $x.verdict, $x.n, (Fmt $x.rule_r), (Fmt $x.control_r), (Halves $ch.rule_minus_control_halves), $ch.symbols_positive)
        $dg = $cp.Value.diag.($sp.Name)
        if ($null -ne $dg -and $dg.rule.n -gt 0) {
          Write-Host ("     до издержек {0}R (случайный вход {1}R); издержки круга {2}R, funding {3}R" -f `
              (Fmt $dg.rule.avg_gross_r), (Fmt $dg.ctrl.avg_gross_r), (Fmt $dg.rule.avg_cost_r), (Fmt $dg.rule.avg_funding_r))
          Write-Host ("     выходы: {0}" -f (Shares $dg.rule.exit_share $WHY))
          if ($null -ne $dg.rule.mfe_reached) { Write-Host ("     дошли до: {0}" -f (Shares $dg.rule.mfe_reached $null)) }
          $tl = $dg.rule.tail
          if ($null -ne $tl) {
            Write-Host ("     хвост (лучший ход от +{0}R): сделок {1}, лучший ход {2}R, итог {3}R, отдано от пика {4}R" -f `
                $tl.from_r, $tl.n, (Fmt $tl.avg_mfe_r), (Fmt $tl.avg_r), (Fmt $tl.avg_giveback_r))
          }
        }
        $sm = $x.summary.($sp.Name + ".channel")
        if ($null -ne $sm -and $null -ne $sm.curve) {
          $ht = @($sm.halves | ForEach-Object { [double]$_.n * [double]$_.avg_r })
          Write-Host ("     сумма {0}R (по половинам {1}), просадка {2}R" -f `
              (Fmt $sm.curve.total_r), (Halves $ht), (Fmt $sm.curve.max_drawdown_r))
        }
      }
    }
  }
}

foreach ($tf in ($Timeframes -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })) {
  $sw = [Diagnostics.Stopwatch]::StartNew()
  Write-Host ""
  Write-Host "=== $tf · $($PARTS[$Side]) ==="
  $r = (Get-Probe $tf $true $true).data
  while ($r.status -eq "busy") {
    Write-Host ("  сервер занят ({0}) — жду {1} с" -f $r.running, $PollSec)
    Start-Sleep -Seconds $PollSec
    $r = (Get-Probe $tf $true $true).data
  }
  if ($r.note) { Write-Host ("  " + $r.note) }
  while ($r.status -eq "computing") {
    Write-Host ("  {0} · {1} мин" -f $r.progress, [math]::Round($sw.Elapsed.TotalMinutes, 1))
    Start-Sleep -Seconds $PollSec
    $r = (Get-Probe $tf $false $true).data
  }
  if ($r.status -ne "done") {
    Write-Host ("  {0}: {1} {2}" -f $r.status, $r.error, $r.note)
    continue
  }
  $full = Get-Probe $tf $false $false
  [IO.File]::WriteAllText((Join-Path $dir "$tf.json"), $full.text, (New-Object Text.UTF8Encoding $false))
  Show-Probe $full.data
  if ($full.data.errors) {
    $errs = @($full.data.errors.PSObject.Properties | ForEach-Object { "{0}: {1}" -f $_.Name, $_.Value })
    if ($errs.Count) { Write-Host ("  без данных: " + ($errs -join "; ")) }
  }
  Write-Host ("  {0} мин" -f [math]::Round($sw.Elapsed.TotalMinutes, 1))
}
Write-Host ""
Write-Host ("Готово: " + $dir)
