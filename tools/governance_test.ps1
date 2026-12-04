$ErrorActionPreference = "Stop"
$base = "http://127.0.0.1:18765"

function Post-Json($path, $body) {
  $json = if ($body -is [string]) { $body } else { $body | ConvertTo-Json -Depth 6 }
  return Invoke-RestMethod -Uri ($base + $path) -Method POST -Body $json -ContentType "application/json" -TimeoutSec 30
}

Write-Host "== A. protocol publish without service -> needs_attention =="
$ready = (Invoke-RestMethod -Uri ($base + "/api/tasks?status=ready&limit=1") -TimeoutSec 20).tasks[0]
if (-not $ready) { Write-Host "  no ready task"; exit 1 }
try {
  $r = Post-Json ("/api/tasks/" + $ready.id + "/publish") @{ channel = "protocol" }
  Write-Host ("  unexpected ok: " + $r.message)
} catch {
  Write-Host ("  blocked as expected: " + $_.ErrorDetails.Message)
}
$detail = (Invoke-RestMethod -Uri ($base + "/api/tasks/" + $ready.id) -TimeoutSec 20).task
Write-Host ("  status=" + $detail.status + " reason=" + $detail.terminal_reason)

Write-Host "== B. open rpa channel then retry publish =="
$null = Post-Json "/api/channels/local/rpa" @{ action = "open"; reason = "smoke test breaker" }
$channels = Invoke-RestMethod -Uri ($base + "/api/channels") -TimeoutSec 20
$state = ($channels.channels.shops | Where-Object { $_.shop_id -eq "local" }).channels.rpa
Write-Host ("  rpa state=" + $state.state + " reason=" + $state.reason)

$retry = (Invoke-RestMethod -Uri ($base + "/api/tasks?status=needs_attention&limit=1") -TimeoutSec 20).tasks[0]
if ($retry) {
  $null = Post-Json ("/api/tasks/" + $retry.id + "/retry") @{}
  Start-Sleep -Seconds 2
  try {
    $r = Post-Json ("/api/tasks/" + $retry.id + "/publish") @{ channel = "rpa" }
    Write-Host ("  unexpected ok: " + $r.message)
  } catch {
    Write-Host ("  rpa refused as expected: " + $_.ErrorDetails.Message)
  }
}

Write-Host "== C. HALF_OPEN probe transition =="
$null = Post-Json "/api/channels/local/rpa" @{ action = "probe" }
$channels = Invoke-RestMethod -Uri ($base + "/api/channels") -TimeoutSec 20
$state = ($channels.channels.shops | Where-Object { $_.shop_id -eq "local" }).channels.rpa
Write-Host ("  rpa state=" + $state.state)

Write-Host "== D. resume shop and close channel =="
$null = Post-Json "/api/channels/local/rpa" @{ action = "resume"; reason = "smoke test cleanup" }
$channels = Invoke-RestMethod -Uri ($base + "/api/channels") -TimeoutSec 20
$shop = $channels.channels.shops | Where-Object { $_.shop_id -eq "local" }
Write-Host ("  suspended=" + $shop.suspended + " rpa=" + $shop.channels.rpa.state + " protocol=" + $shop.channels.protocol.state)

Write-Host "== E. dedupe thresholds and specs are editable =="
$specs = Invoke-RestMethod -Uri ($base + "/api/specs") -TimeoutSec 20
$main = $specs.specs | Where-Object { $_.position_type -eq "main" }
Write-Host ("  main spec: min=" + $main.duration_min + " max=" + $main.duration_max + " recommended=" + $main.duration_recommended + " ratios=" + ($main.aspect_ratios -join "/"))
$patched = Invoke-RestMethod -Uri ($base + "/api/specs/" + $main.spec_id) -Method PATCH -Body (@{ duration_recommended = 15; extra_rules = "smoke test" } | ConvertTo-Json) -ContentType "application/json"
Write-Host ("  patch ok recommended=" + $patched.spec.duration_recommended)

Write-Host "== F. readiness gate requires evidence =="
try {
  $null = Post-Json "/api/readiness" @{ module = "soutui"; shop = "local"; check_item = 3; result = "通过"; evidence = "" }
  Write-Host "  unexpected ok"
} catch {
  Write-Host ("  rejected as expected: " + $_.ErrorDetails.Message)
}
$ok = Post-Json "/api/readiness" @{ module = "soutui"; shop = "local"; check_item = 3; result = "通过"; evidence = "smoke: publish path verified on rpa queue" }
Write-Host ("  saved check_item 3 -> " + ($ok.checks | Where-Object { $_.check_item -eq 3 }).result)

Write-Host "== G. alert ack =="
$alerts = (Invoke-RestMethod -Uri ($base + "/api/alerts") -TimeoutSec 20).alerts
Write-Host ("  open alerts=" + @($alerts | Where-Object { -not $_.acked_at }).Count)
$null = Post-Json "/api/alerts/ack-all" @{}
$alerts = (Invoke-RestMethod -Uri ($base + "/api/alerts") -TimeoutSec 20).alerts
Write-Host ("  after ack open=" + @($alerts | Where-Object { -not $_.acked_at }).Count)
