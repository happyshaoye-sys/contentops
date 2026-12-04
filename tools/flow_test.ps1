$ErrorActionPreference = "Stop"
$base = "http://127.0.0.1:18765"

function Post-Json($path, $body) {
  $json = if ($body -is [string]) { $body } else { $body | ConvertTo-Json -Depth 6 }
  return Invoke-RestMethod -Uri ($base + $path) -Method POST -Body $json -ContentType "application/json" -TimeoutSec 30
}

Write-Host "== 1. create 2 micro_detail tasks =="
$created = Post-Json "/api/tasks" @{
  product_ids = "1103060244846"; shop_id = "local"; module = "content"
  position_type = "micro_detail"; generator = "template"; count = 2; batch_id = "FLOW1"
  publish_channel = "guanghe"
}
$created.created | ForEach-Object { Write-Host ("  created " + $_.id + " " + $_.position_type) }

Write-Host "== 2. wait for generation + dedupe =="
$ids = @($created.created | ForEach-Object { $_.id })
$rows = @()
for ($attempt = 0; $attempt -lt 40; $attempt++) {
  Start-Sleep -Seconds 3
  $rows = @((Invoke-RestMethod -Uri ($base + "/api/tasks?q=1103060244846") -TimeoutSec 20).tasks | Where-Object { $ids -contains $_.id })
  $pending = @($rows | Where-Object { $_.status -in @("pending", "fetching", "generating") })
  if (($pending.Count -eq 0) -and ($rows.Count -eq $ids.Count)) { break }
}
$rows | ForEach-Object { Write-Host ("  " + $_.id.Substring(0,8) + " " + $_.status + " sim=" + $_.similarity + " variant=" + $_.variant_id) }

$ready = @($rows | Where-Object { $_.status -eq "ready" })
if ($ready.Count -eq 0) { Write-Host "no ready task, abort"; exit 1 }
$target = $ready[0]

Write-Host "== 3. submit publish on rpa channel =="
$result = Post-Json ("/api/tasks/" + $target.id + "/publish") @{ channel = "rpa" }
Write-Host ("  " + $result.message)

Write-Host "== 4. simulate extension claiming queue =="
$next = Invoke-RestMethod -Uri ($base + "/api/rpa/next?shop_id=local&client=simulator") -TimeoutSec 20
if (-not $next.item) { Write-Host "  queue empty"; exit 1 }
$item = $next.item
Write-Host ("  claimed " + $item.task_id.Substring(0,8) + " action=" + $item.action)
$video = Invoke-WebRequest -Uri $item.payload.video_url -UseBasicParsing -TimeoutSec 30
Write-Host ("  video downloadable " + [math]::Round($video.RawContentLength / 1024) + " KB")

Write-Host "== 5. report execution result =="
$reported = Post-Json ("/api/rpa/" + $item.rpa_id + "/result") @{
  task_id = $item.task_id; state = "submitted"; receipt = "9001"; message = "simulator submitted"
}
Write-Host ("  " + $reported.message)

Write-Host "== 6. verify state and quota =="
$detail = (Invoke-RestMethod -Uri ($base + "/api/tasks/" + $target.id) -TimeoutSec 20).task
Write-Host ("  status=" + $detail.status + " receipt=" + $detail.receipt)
$publishes = Invoke-RestMethod -Uri ($base + "/api/publishes") -TimeoutSec 20
$totalQuota = ($publishes.quotas | Measure-Object -Property total -Sum).Sum
Write-Host ("  publish rows=" + @($publishes.publishes).Count + " quota total=" + $totalQuota)
$overview = Invoke-RestMethod -Uri ($base + "/api/overview") -TimeoutSec 20
Write-Host ("  overview published_today=" + $overview.kpi.published_today + " block_rate=" + $overview.kpi.block_rate)
