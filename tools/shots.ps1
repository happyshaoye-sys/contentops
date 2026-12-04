param(
  [string[]]$Routes = @("overview", "tasks", "outputs", "materials", "publish", "channels", "specs", "readiness", "modules", "insights", "settings"),
  [int]$Width = 1600,
  [int]$Height = 1100
)
$root = "E:\06-运营\小插件\内容管理看板"
$chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe"
$shots = Join-Path $root "data\_shots"
New-Item -ItemType Directory -Force -Path $shots | Out-Null
foreach ($route in $Routes) {
  $profile = Join-Path $env:TEMP ("dsh-shot-" + $route)
  New-Item -ItemType Directory -Force -Path $profile | Out-Null
  $target = Join-Path $shots "$route.png"
  Remove-Item $target -ErrorAction SilentlyContinue
  $args = @(
    "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--hide-scrollbars", "--user-data-dir=$profile", "--window-size=$Width,$Height",
    "--virtual-time-budget=7000", "--screenshot=$target",
    "http://127.0.0.1:18765/#$route"
  )
  Start-Process -FilePath $chrome -ArgumentList $args -NoNewWindow -Wait -RedirectStandardError (Join-Path $env:TEMP "shot-$route.err") | Out-Null
  if (Test-Path $target) {
    Write-Host ("{0,-11} {1} KB" -f $route, [math]::Round((Get-Item $target).Length / 1024))
  } else {
    Write-Host ("{0,-11} FAILED" -f $route)
  }
}
