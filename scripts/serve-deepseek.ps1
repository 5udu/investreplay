# 仅本次启动使用本机 DeepSeek 配置，工作台仍按轮授权。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$oldConfig = $env:RESEARCH_AGENT_CONFIG
$oldPath = $env:PYTHONPATH
Push-Location $root
try {
    $env:RESEARCH_AGENT_CONFIG = Join-Path $root 'config/deepseek.example.toml'
    $env:PYTHONPATH = "$(Join-Path $root 'src');$oldPath"
    $python = Join-Path $root '.venv/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $python)) { $python = 'python' }
    & $python -m research_agent serve
    if ($LASTEXITCODE -ne 0) { throw '工作台启动失败，请检查项目依赖和端口。' }
} finally {
    $env:RESEARCH_AGENT_CONFIG = $oldConfig
    $env:PYTHONPATH = $oldPath
    Pop-Location
}
