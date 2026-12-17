# Окна входа каскада по времени (#session-gate-2026-12-17).
# Запуск: .\scripts\session-gate.ps1 -Api $API -Token $TOKEN
# Берёт /analytics/session-gate: по окнам asia (00–08 UTC) и sun_mon (вс и пн UTC)
# история до 18.12 и проверка вперёд по правилу, заданному до неё: внутри и вне окна
# по ≥150 сделок, разница среднего R ≤ −0.10 и верх 95% интервала по дням < 0 —
# accept; разница ≥ 0 или 600 сделок в окне без accept — reject; иначе — сбор.
# Ничего не меняет. Блок включается переменной SESSION_GATE_MODE=enforce.
# Итог — таблица на экране и полный JSON сервера в session-gate-<дата-время>.json.
param(
  [Parameter(Mandatory = $true)][string]$Api,
  [Parameter(Mandatory = $true)][string]$Token
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$headers = @{ "X-Owner-Token" = $Token }
$uri = $Api.TrimEnd("/") + "/analytics/session-gate"
$resp = Invoke-WebRequest -Uri $uri -Headers $headers -UseBasicParsing -TimeoutSec 300
$text = [Text.Encoding]::UTF8.GetString($resp.RawContentStream.ToArray())
$file = Join-Path (Get-Location) ("session-gate-" + (Get-Date -Format "yyyyMMdd-HHmm") + ".json")
[IO.File]::WriteAllText($file, $text, (New-Object Text.UTF8Encoding($false)))
$res = $text | ConvertFrom-Json

function Num($v) {
  if ($null -eq $v) { return "—" }
  return ("{0:+0.000;-0.000;0.000}" -f [double]$v)
}

function Ci($v) {
  if ($null -eq $v) { return "—" }
  return ("[{0}; {1}]" -f (Num $v[0]), (Num $v[1]))
}

Write-Host ("режим {0}, части в enforce: {1}" -f $res.mode, (@($res.parts) -join ", "))
Write-Host ("история: {0} сделок, средний R {1}, половины делятся на {2}" -f `
    $res.history.trades, (Num $res.history.r), $res.history.half_at)
Write-Host ("вперёд с {0}: {1} сделок, средний R {2}" -f `
    $res.rule.forward_since, $res.forward.trades, (Num $res.forward.r))
foreach ($part in @("asia", "sun_mon")) {
  $h = $res.history.$part
  $f = $res.forward.$part
  Write-Host ""
  Write-Host ("[{0}] {1}" -f $part, $res.windows.$part)
  Write-Host ("  история: в окне {0} сд. {1}R, вне {2} сд. {3}R, разница {4} {5}, по половинам {6} / {7}" -f `
      $h.n_in, (Num $h.r_in), $h.n_out, (Num $h.r_out), (Num $h.diff), (Ci $h.ci95), `
      (Num $h.halves[0]), (Num $h.halves[1]))
  Write-Host ("  вперёд:  в окне {0} сд. {1}R, вне {2} сд. {3}R, разница {4} {5}, дней {6} — ВЕРДИКТ {7}" -f `
      $f.n_in, (Num $f.r_in), $f.n_out, (Num $f.r_out), (Num $f.diff), (Ci $f.ci95), $f.days, $f.verdict)
}
Write-Host ""
Write-Host ("полный ответ: {0}" -f $file)
