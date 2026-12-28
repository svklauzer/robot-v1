# Ревизия монет Дончиана (#donchian-coins-2026-12-28).
# Запуск: .\scripts\donchian-coins.ps1 -Api $API -Token $TOKEN
#         .\scripts\donchian-coins.ps1 -Api $API -Token $TOKEN -Timeframes "1d"
# Для каждого ТФ запускает /analytics/donchian-coins?tf=…&refresh=true и опрашивает без
# refresh, пока не будет готово. Сервер гонит клетку, которой книга торгует сейчас, по всей
# истории каждой монеты против случайного входа в том же фолде и проверяет вперёд, помогло
# бы исключение монет, отобранных только по прошлым фолдам. Одновременно идёт один расчёт
# и не во время подбора, пробы или симуляции риска — тогда скрипт ждёт. Торговля не меняется.
# Итог — сводка на экране и полный JSON сервера по каждому ТФ в папке
# donchian-coins-<дата-время>.
param(
  [Parameter(Mandatory = $true)][string]$Api,
  [Parameter(Mandatory = $true)][string]$Token,
  [string]$Timeframes = "1d,4h,1h,1w",
  [int]$PollSec = 20
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$headers = @{ "X-Owner-Token" = $Token }
$base = $Api.TrimEnd("/")
$dir = Join-Path (Get-Location) ("donchian-coins-" + (Get-Date -Format "yyyyMMdd-HHmm"))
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

function Get-Coins([string]$tf, [bool]$refresh) {
  $uri = "$base/analytics/donchian-coins?tf=$tf"
  if ($refresh) { $uri += "&refresh=true" }
  $text = Get-Raw $uri
  return @{ text = $text; data = ($text | ConvertFrom-Json) }
}

function Num($v) {
  if ($null -eq $v) { return "—" }
  return ("{0:+0.000;-0.000;0.000}" -f [double]$v)
}

function Show-Coins($res) {
  foreach ($g in $res.groups.PSObject.Properties) {
    foreach ($s in $g.Value.sides.PSObject.Properties) {
      $x = $s.Value
      Write-Host ("  [{0} {1}] клетка {2}: сделок {3}, средний R {4}" -f $g.Name, $s.Name, $x.cell, $x.trades, (Num $x.avg_r))
      foreach ($c in $x.categories.PSObject.Properties) {
        Write-Host ("    {0}: {1}" -f $c.Name, (@($c.Value) -join ", "))
      }
      foreach ($r in @("A", "B")) {
        $f = $x.forward.$r
        Write-Host ("    правило {0}: польза вперёд {1}R, исключено сделок {2}, фолдов в плюсе {3}, наугад не хуже {4} — обосновано: {5}" -f `
            $r, (Num $f.gain_r), $f.excluded_trades, $f.folds_positive, $f.p_random, $f.justified)
      }
    }
  }
}

foreach ($tf in ($Timeframes -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })) {
  $sw = [Diagnostics.Stopwatch]::StartNew()
  Write-Host ""
  Write-Host "=== $tf ==="
  $resp = Get-Coins $tf $true
  while ($resp.data.status -eq "busy") {
    Write-Host ("  занято: {0} {1} — жду {2} с" -f $resp.data.running, $resp.data.running_tf, $PollSec)
    Start-Sleep -Seconds $PollSec
    $resp = Get-Coins $tf $true
  }
  while ($resp.data.status -in @("started", "computing")) {
    if ($resp.data.progress) { Write-Host ("  {0} ({1} с)" -f $resp.data.progress, [int]$sw.Elapsed.TotalSeconds) }
    Start-Sleep -Seconds $PollSec
    $resp = Get-Coins $tf $false
  }
  [IO.File]::WriteAllText((Join-Path $dir "$tf.json"), $resp.text, $utf8)
  if ($resp.data.status -ne "done") {
    Write-Host ("  статус {0}: {1}" -f $resp.data.status, $resp.data.error)
    continue
  }
  Show-Coins $resp.data
}
Write-Host ""
Write-Host ("готово: {0}" -f $dir)
