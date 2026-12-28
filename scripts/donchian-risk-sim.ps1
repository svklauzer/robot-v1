# Риск книг Дончиана по таймфреймам (#donchian-risk-sim-2026-12-17).
# Запуск: .\scripts\donchian-risk-sim.ps1 -Api $API -Token $TOKEN
#         .\scripts\donchian-risk-sim.ps1 -Api $API -Token $TOKEN -Timeframes "4h"
# Для каждого ТФ запускает /analytics/donchian-risk-sim?tf=…&refresh=true и опрашивает
# без refresh, пока не будет готово. Сервер берёт сделки вне выборки сторон, получивших
# accept подбора, гонит их через один счёт книги на сетке риска 0.2–1% и считает блочный
# бутстреп годовой просадки. Одновременно идёт один расчёт и не во время подбора или
# пробы — тогда скрипт ждёт. Риск книг не меняется.
# Итог — таблица на экране и полный JSON сервера по каждому ТФ в папке
# donchian-risk-sim-<дата-время>.
param(
  [Parameter(Mandatory = $true)][string]$Api,
  [Parameter(Mandatory = $true)][string]$Token,
  [string]$Timeframes = "1d,4h,1h",
  [int]$PollSec = 20
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$headers = @{ "X-Owner-Token" = $Token }
$base = $Api.TrimEnd("/")
$dir = Join-Path (Get-Location) ("donchian-risk-sim-" + (Get-Date -Format "yyyyMMdd-HHmm"))
New-Item -ItemType Directory -Path $dir -Force | Out-Null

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

function Get-Sim([string]$tf, [bool]$refresh) {
  $uri = "$base/analytics/donchian-risk-sim?tf=$tf"
  if ($refresh) { $uri += "&refresh=true" }
  $text = Get-Raw $uri
  return @{ text = $text; data = ($text | ConvertFrom-Json) }
}

function Pct($v) {
  if ($null -eq $v) { return "—" }
  return ("{0:0.0}%" -f ([double]$v * 100))
}

function Show-Sim($res) {
  if ($res.note) { Write-Host ("  " + $res.note) }
  foreach ($a in @($res.accepted)) {
    Write-Host ("  accept подбора: {0} {1}, клетка сейчас {2}" -f $a.group, $a.side, $a.selected_now)
  }
  if ($res.oos) {
    Write-Host ("  вне выборки: {0} — {1}, сделок {2}, монет {3}, средний R {4}" -f `
        $res.oos.from, $res.oos.to, $res.oos.trades, $res.oos.symbols, $res.oos.avg_r)
  }
  if ($res.bootstrap -and $res.bootstrap.paths) {
    Write-Host ("  бутстреп: {0} траекторий по {1} дней из блоков по {2} дней (блоков {3}); плечо книги {4}x; стоп-кран {5}" -f `
        $res.bootstrap.paths, $res.bootstrap.horizon_days, $res.bootstrap.block_days, $res.bootstrap.blocks, $res.max_leverage, (Pct $res.kill_dd))
  }
  if (@($res.rows).Count -eq 0) { return }
  Write-Host "  риск  | в год, факт | просадка, факт | пропуск по плечу | просадка за год p50 / p95 / p99 | доля до стоп-крана | вся история: в год / просадка"
  foreach ($r in @($res.rows)) {
    $b = $r.boot
    Write-Host ("  {0,4}% | {1,11} | {2,14} | {3,16} | {4} / {5} / {6} | {7} | {8} / {9}" -f `
        $r.risk_pct, (Pct $r.cagr), (Pct $r.max_dd), (Pct $r.skipped_margin_share), (Pct $b.dd_p50), (Pct $b.dd_p95), `
        (Pct $b.dd_p99), (Pct $b.p_kill), (Pct $r.full.cagr), (Pct $r.full.max_dd))
  }
  $rec = if ($null -ne $res.recommended_risk_pct) { "$($res.recommended_risk_pct)%" } else { "ни один риск сетки" }
  Write-Host ("  рекомендованный риск (p95 не больше {0}, p99 не больше {1}): {2}; сейчас у книги {3}%" -f `
      (Pct $res.criteria.dd_p95_max), (Pct $res.criteria.dd_p99_max), $rec, $res.risk_now_pct)
  # (#donchian-recalc-2026-12-28) тот же расчёт только по последнему фолду — для решения, рекомендацию выше не меняет
  $rc = $res.recent
  if ($null -eq $rc) { return }
  if (-not $rc.trades) { Write-Host ("  последний фолд с {0}: сделок нет" -f $rc.from); return }
  $rrec = if ($null -ne $rc.recommended_risk_pct) { "$($rc.recommended_risk_pct)%" } else { "ни один риск сетки" }
  Write-Host ("  только последний фолд {0} — {1}: сделок {2}, средний R {3}; риск по тому же правилу: {4}" -f `
      $rc.from, $rc.to, $rc.trades, $rc.avg_r, $rrec)
  if ($rc.bootstrap_error) { Write-Host ("    бутстреп: {0}" -f $rc.bootstrap_error) }
  foreach ($r in @($rc.rows)) {
    $b = $r.boot
    Write-Host ("    {0,4}% | в год {1} | просадка {2} | за год p95 {3} / p99 {4}" -f `
        $r.risk_pct, (Pct $r.cagr), (Pct $r.max_dd), (Pct $b.dd_p95), (Pct $b.dd_p99))
  }
}

foreach ($tf in ($Timeframes -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })) {
  $sw = [Diagnostics.Stopwatch]::StartNew()
  Write-Host ""
  Write-Host "=== $tf ==="
  $resp = Get-Sim $tf $true
  while ($resp.data.status -eq "busy") {
    Write-Host ("  сервер занят ({0}) — жду {1} с" -f $resp.data.running, $PollSec)
    Start-Sleep -Seconds $PollSec
    $resp = Get-Sim $tf $true
  }
  while ($resp.data.status -eq "computing") {
    Write-Host ("  {0} · {1} мин" -f $resp.data.progress, [math]::Round($sw.Elapsed.TotalMinutes, 1))
    Start-Sleep -Seconds $PollSec
    $resp = Get-Sim $tf $false
  }
  if ($resp.data.status -ne "done") {
    Write-Host ("  {0}: {1} {2}" -f $resp.data.status, $resp.data.error, $resp.data.note)
    continue
  }
  [IO.File]::WriteAllText((Join-Path $dir "$tf.json"), $resp.text, (New-Object Text.UTF8Encoding $false))
  Show-Sim $resp.data
  Write-Host ("  {0} мин" -f [math]::Round($sw.Elapsed.TotalMinutes, 1))
}
Write-Host ""
Write-Host ("Готово: " + $dir)
