# 看门狗：等扩展版本升到目标版本后，自动跑发布页取证（进入「发布作品」编辑器）。
# 用法：powershell -ExecutionPolicy Bypass -File tools\watch_and_probe.ps1 -Target 2.32.0 -Minutes 25

param(
  [string]$Target = "2.32.0",
  [int]$Minutes = 25
)

$ErrorActionPreference = "SilentlyContinue"
$base = "http://127.0.0.1:18765"
$deadline = (Get-Date).AddMinutes($Minutes)
$python = "D:\python\python.exe"

function Version-GE([string]$a, [string]$b) {
  $left = ($a -split '\.') | ForEach-Object { [int]($_ -replace '\D', '') }
  $right = ($b -split '\.') | ForEach-Object { [int]($_ -replace '\D', '') }
  for ($i = 0; $i -lt [Math]::Max($left.Count, $right.Count); $i++) {
    $l = if ($i -lt $left.Count) { $left[$i] } else { 0 }
    $r = if ($i -lt $right.Count) { $right[$i] } else { 0 }
    if ($l -gt $r) { return $true }
    if ($l -lt $r) { return $false }
  }
  return $true
}

Write-Host "等待执行端升级到 $Target（最多 $Minutes 分钟）…"
$ready = $false
while ((Get-Date) -lt $deadline) {
  try {
    $info = Invoke-RestMethod "$base/api/rpa/info" -TimeoutSec 8
    $version = [string]$info.rpa.version
    $online = [bool]$info.rpa.online
    if ($online -and $version -and (Version-GE $version $Target)) {
      Write-Host "检测到执行端 $version（在线），开始取证…"
      $ready = $true
      break
    }
    Write-Host ("  当前：在线={0} 版本={1}" -f $online, ($(if ($version) { $version } else { "未知" })))
  } catch {
    Write-Host "  中台暂时不可达，稍后重试"
  }
  Start-Sleep -Seconds 10
}

if (-not $ready) {
  Write-Host "超时：执行端未升级到 $Target，取证未执行。"
  exit 1
}

# 1) 发布页取证（进入「发布作品」编辑器）
$body = @{ url = "https://creator.guanghe.taobao.com/"; enter_editor = $true } | ConvertTo-Json
try {
  $created = Invoke-RestMethod "$base/api/content/probe" -Method Post -ContentType "application/json; charset=utf-8" `
    -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 60
  Write-Host "排队取证：$($created.message)"
} catch {
  Write-Host "取证接口失败：$($_.Exception.Message)"
  exit 1
}

# 2) 等任务完成
$rpaId = $created.probe_id
$done = $false
for ($i = 0; $i -lt 40; $i++) {
  Start-Sleep -Seconds 3
  $result = & $python -c "import sqlite3,sys;c=sqlite3.connect(r'data/jobs.sqlite3');r=c.execute('SELECT status FROM rpa_queue WHERE rpa_id=?',('$rpaId',)).fetchone();print(r[0] if r else '')"
  if ($result -in @("done", "failed")) { $done = $true; break }
}
Write-Host ("取证任务结束：{0}" -f $(if ($done) { "已结束" } else { "超时" }))

# 3) 写出可读报告
& $python tools/probe_dump.py
Write-Host "报告：data/_shots/probe_readable.txt"
