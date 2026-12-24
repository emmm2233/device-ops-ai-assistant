# 一键演示：建库（若缺）→ 起 Web → 打印地址
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File run-demo.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$env:PYTHONPATH = "."
if (-not (Test-Path "data\ops.db")) {
    Write-Host "[1/3] 初始化数据库 ..."
    python -m app.db init
} else {
    Write-Host "[1/3] 数据库已存在，跳过初始化"
}
Write-Host "[2/3] 自检 ..."
python -m app.smoke | Out-Host
Write-Host "[3/3] 启动 Web 演示 -> http://127.0.0.1:8765  (Ctrl+C 退出)"
python -m app.web
