# Выгрузка результатов Дончиана для разбора (#donchian-review-2026-12-28).
# Запуск: .\scripts\donchian-export.ps1 -Api $API -Token $TOKEN
# Берёт /donchian/books, а по каждому ТФ — /donchian/state (капитал, позиции, сделки, итоги
# по режиму, стороне, группе, издержки) и /donchian/live (режим, блокеры, счёт live,
# разрывы исполнения, баланс биржи). Если на сервере уже есть /donchian/export (полная
# история сделок без обрезки до 100), берёт и его; нет — пропускает.
# Ничего не меняет. Итог — папка donchian-export-<дата-время> с JSON по каждому ответу
# и короткая сводка на экране.
param(
  [Parameter(Mandatory = $true)][string]$Api,
  [Parameter(Mandatory = $true)][string]$Token,
  [string]$Timeframes = "1w,1d,4h,1h,15m,5m"
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$headers = @{ "X-Owner-Token" = $Token }
$base = $Api.TrimEnd("/")
$dir = Join-Path (Get-Location) ("donchian-export-" + (Get-Date -Format "yyyyMMdd-HHmm"))
New-Item -ItemType Directory -Path $dir -Force | Out-Null
$utf8 = New-Object Text.UTF8Encoding($false)

function Save-Get([string]$path, [string]$file, [bool]$optional = $false) {
  $uri = "$base$path"
  for ($try = 1; $try -le 5; $try++) {
    try {
      $resp = Invoke-WebRequest -Uri $uri -Headers $headers -UseBasicParsing -TimeoutSec 300
      $text = [Text.Encoding]::UTF8.GetString($resp.RawContentStream.ToArray())
      [IO.File]::WriteAllText((Join-Path $dir $file), $text, $utf8)
      return ($text | ConvertFrom-Json)
    } catch {
      $code = $null
      if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
      if ($optional -and ($code -eq 404 -or $code -eq 405)) {
        Write-Host ("  {0}: на сервере ещё нет — пропуск" -f $path)
        return $null
      }
      Write-Host ("  {0}: нет ответа ({1}) — повтор через 10 с" -f $path, $_.Exception.Message)
      Start-Sleep -Seconds 10
    }
  }
  Write-Host ("  {0}: не получено" -f $path)
  return $null
}

function Num($v, [string]$fmt = "{0:0.000}") {
  if ($null -eq $v) { return "—" }
  return ($fmt -f [double]$v)
}

$books = Save-Get "/donchian/books" "books.json"
if ($books) {
  Write-Host ("ТФ в торговле: {0}" -f (@($books.timeframes_setting) -join ", "))
}
foreach ($tf in ($Timeframes -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })) {
  Write-Host ""
  Write-Host "=== $tf ==="
  $st = Save-Get "/donchian/state?tf=$tf" "state-$tf.json"
  $lv = Save-Get "/donchian/live?tf=$tf" "live-$tf.json"
  $null = Save-Get "/donchian/export?tf=$tf" "export-$tf.json" $true
  if ($st) {
    $t = $st.totals
    Write-Host ("  сделок {0}, в плюсе {1}, средний R {2}, сумма R {3}; открыто {4}" -f `
        $t.closed, $t.wins, (Num $t.avg_r), (Num $t.sum_r), @($st.positions).Count)
    foreach ($m in @("paper", "dry_run", "live")) {
      $x = $st.by_mode.$m
      if ($x -and $x.closed) { Write-Host ("  {0}: {1} сделок, средний R {2}, сумма R {3}" -f $m, $x.closed, (Num $x.avg_r), (Num $x.sum_r)) }
    }
  }
  if ($lv) {
    Write-Host ("  режим: {0} (настроено {1})" -f $lv.effective_mode, $lv.configured_mode)
  }
}
Write-Host ""
Write-Host ("готово: {0}" -f $dir)
