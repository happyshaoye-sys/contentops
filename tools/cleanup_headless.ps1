# 清理测试遗留的无头 Chrome：只杀「--headless / dsh-* 临时配置」的进程，绝不动日常浏览器。
# 用法：powershell -ExecutionPolicy Bypass -File tools\cleanup_headless.ps1

$ErrorActionPreference = "SilentlyContinue"

$all = @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'")
$mine = @($all | Where-Object {
  $_.CommandLine -like "*--headless*" -or
  $_.CommandLine -like "*dsh-cdp-profile*" -or
  $_.CommandLine -like "*dsh-click*" -or
  $_.CommandLine -like "*dsh-kw*" -or
  $_.CommandLine -like "*dsh-shot*"
})

Write-Host ("chrome 进程={0}  待清理的无头实例={1}" -f $all.Count, $mine.Count)
foreach ($p in $mine) { Stop-Process -Id $p.ProcessId -Force }
if ($mine.Count) { Start-Sleep -Seconds 3 }

$dirs = @(Get-ChildItem $env:TEMP -Directory -Filter "dsh-*")
$freed = 0
foreach ($d in $dirs) {
  $size = (Get-ChildItem $d.FullName -Recurse -File | Measure-Object -Property Length -Sum).Sum
  Remove-Item $d.FullName -Recurse -Force
  if (-not (Test-Path $d.FullName)) { $freed += [int64]$size }
}

$os = Get-CimInstance Win32_OperatingSystem
$left = @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'")
Write-Host ("清理完成：剩余 chrome {0} 个 · 释放磁盘 {1:N0} MB · 可用内存 {2:N0} MB" -f `
  $left.Count, ($freed / 1MB), ($os.FreePhysicalMemory / 1KB))
