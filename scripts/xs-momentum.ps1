# Кросс-секционный моментум (#xs-momentum-2026-12-28).
# Запуск: .\scripts\xs-momentum.ps1 -Api $API -Token $TOKEN
# Запускает /analytics/xs-momentum?refresh=true и опрашивает без refresh, пока не будет готово.
# Сервер берёт дневки OKX всех символов книг Дончиана и проверяет правило, заданное до прогона:
# лонг верхней трети монет по доходности за 21 день, шорт нижней трети, держать 7 дней,
# издержки и funding; контроль — ранжирование по синтетической истории монет при настоящем
# рынке; соседи L = 7, 14, 28 и walk-forward. Одновременно идёт один расчёт и не во время
# подбора, пробы, ревизии монет или симуляции риска — тогда скрипт ждёт. Торговля не меняется.
# Итог — сводка на экране и полный JSON сервера в папке xs-momentum-<дата-время>.
param(
  [Parameter(Mandatory = $true)][string]$Api,
  [Parameter(Mandatory = $true)][string]$Token,
  [int]$PollSec = 20
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$headers = @{ "X-Owner-Token" = $Token }
$base = $Api.TrimEnd("/")
$dir = Join-Path (Get-Location) ("xs-momentum-" + (Get-Date -Format "yyyyMMdd-HHmm"))
New-Item -ItemType Directory -Path $dir -Force | Out-Null
$utf8 = New-Object Text.UTF8Encoding($false)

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

function Get-Xs([bool]$refresh) {
  $uri = "$base/analytics/xs-momentum"
  if ($refresh) { $uri += "?refresh=true" }
  $text = Get-Raw $uri
  return @{ text = $text; data = ($text | ConvertFrom-Json) }
}

function Pct($v) {
  if ($null -eq $v) { return "—" }
  return ("{0:+0.000;-0.000;0.000}%" -f [double]$v)
}

function Plain($v, [string]$fmt = "0.00") {
  if ($null -eq $v) { return "—" }
  return ([double]$v).ToString($fmt)
}

function Show-Line([string]$name, $b) {
  Write-Host ("  {0}: валовая {1}, издержки {2}, funding {3}, итог {4} в неделю; Шарп {5}, просадка {6}%, дней {7}" -f `
      $name, (Pct $b.gross_week_pct), (Pct $b.cost_week_pct), (Pct $b.funding_week_pct), (Pct $b.net_week_pct), `
      (Plain $b.sharpe), (Plain $b.max_drawdown_pct "0.0"), $b.days)
}

$sw = [Diagnostics.Stopwatch]::StartNew()
Write-Host ""
Write-Host "=== Кросс-секционный моментум ==="
$resp = Get-Xs $true
while ($resp.data.status -eq "busy") {
  Write-Host ("  занято: {0} {1} — жду {2} с" -f $resp.data.running, $resp.data.running_tf, $PollSec)
  Start-Sleep -Seconds $PollSec
  $resp = Get-Xs $true
}
while ($resp.data.status -in @("started", "computing")) {
  if ($resp.data.progress) { Write-Host ("  {0} ({1} с)" -f $resp.data.progress, [int]$sw.Elapsed.TotalSeconds) }
  Start-Sleep -Seconds $PollSec
  $resp = Get-Xs $false
}
[IO.File]::WriteAllText((Join-Path $dir "xs-momentum.json"), $resp.text, $utf8)
$r = $resp.data
if ($r.status -ne "done" -or $r.error) {
  Write-Host ("  статус {0}: {1}" -f $r.status, $r.error)
  Write-Host ("готово: {0}" -f $dir)
  exit 1
}

$w = $r.window
Write-Host ("окно {0} … {1}: {2} дней ({3} недель); монет в отборе {4}–{5}, в среднем {6}" -f `
    $w.from, $w.to, $w.days, $w.weeks, $w.coins_min, $w.coins_max, $w.coins_avg)
if ($r.universe.missing) {
  $miss = @($r.universe.missing.PSObject.Properties | ForEach-Object { $_.Name })
  if ($miss.Count -gt 0) { Write-Host ("нет данных: {0}" -f ($miss -join ", ")) }
}

$p = $r.primary
Write-Host ""
Show-Line ("основное правило L={0}" -f $r.rule.primary_l) $p
Write-Host ("  годовых итог {0}; рынок {1} в неделю; бета к рынку {2}, альфа годовых {3}" -f `
    (Pct $p.net_annual_pct), (Pct $p.market.market_week_pct), (Plain $p.market.beta "0.000"), (Pct $p.market.alpha_annual_pct))
Write-Host ("  половины: итог {0} / {1} в неделю" -f (Pct $p.halves[0].net_week_pct), (Pct $p.halves[1].net_week_pct))
$c = $p.control
Write-Host ("  контроль ({0} книг): правило {1} против {2} (разброс {3}), перевес {4} в неделю; p = {5}, обратный эффект p = {6}, t(HAC) = {7}" -f `
    $c.draws, (Pct $c.rule_gross_week_pct), (Pct $c.control_mean_week_pct), (Pct $c.control_sd_week_pct), `
    (Pct $c.edge_vs_control_week_pct), $c.p, $c.p_reversal, (Plain $c.t_hac_gross))
Write-Host ("  ноги против рынка: лонг {0}, шорт {1} в неделю; funding лонг-ноги, при котором итог = 0: {2}% в день" -f `
    (Pct $p.legs.long_excess_week_pct), (Pct $p.legs.short_excess_week_pct), (Plain $p.breakeven_funding_per_day_pct "0.0000"))

Write-Host ""
Write-Host "Соседи и сетка L (то же окно):"
foreach ($g in $r.grid.PSObject.Properties) { Show-Line ("L={0}" -f $g.Name) $g.Value }

Write-Host ""
Write-Host "Walk-forward (L выбирается по прошлым фолдам):"
foreach ($f in $r.wfo.folds) {
  Write-Host ("  фолд {0} ({1} … {2}): выбран L={3}, итог {4} в неделю (основное правило {5})" -f `
      $f.fold, $f.from, $f.to, $f.chosen_l, (Pct $f.oos_net_week_pct), (Pct $f.primary_net_week_pct))
}
Write-Host ("  вне выборки в сумме: итог {0} в неделю, дней {1}" -f (Pct $r.wfo.oos_net_week_pct), $r.wfo.oos_days)

Write-Host ""
Write-Host "По годам (основное правило):"
foreach ($y in $p.by_year) {
  Write-Host ("  {0}: валовая {1}, итог {2} в неделю, дней {3}" -f $y.year, (Pct $y.gross_week_pct), (Pct $y.net_week_pct), $y.days)
}

Write-Host ""
Write-Host "Вклад монет в валовую (больше всех и меньше всех):"
$coins = @($r.coins)
$show = @($coins | Select-Object -First 5) + @($coins | Select-Object -Last 5)
foreach ($k in $show) {
  Write-Host ("  {0}: {1} (доля {2}), в лонге {3}, в шорте {4}" -f $k.symbol, (Pct $k.gross_contrib_pct), `
      (Plain $k.share_of_gross "0.00"), (Plain $k.long_share "0.00"), (Plain $k.short_share "0.00"))
}

$v = $r.verdict
Write-Host ""
Write-Host ("ВЕРДИКТ: {0}" -f $v.verdict)
foreach ($cond in $v.conditions.PSObject.Properties) { Write-Host ("  {0}: {1}" -f $cond.Name, $cond.Value) }
if ($v.reversal) { Write-Host "  обратный эффект значим — торговать его можно только после отдельной проверки вперёд" }
Write-Host ""
Write-Host ("готово: {0}" -f $dir)
