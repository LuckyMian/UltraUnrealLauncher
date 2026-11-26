param([switch]$SmokeTest)
$ErrorActionPreference = 'Stop'
$projectPython = Join-Path $PSScriptRoot '.conda\python.exe'
if (-not (Test-Path -LiteralPath $projectPython)) {
    throw '项目环境尚未就绪，请先运行 setup.ps1。'
}
# 仅为当前进程指定项目环境，不依赖终端激活状态。
$env:WB_CONDA_PY_ENV = Join-Path $PSScriptRoot '.conda'
$env:WB_CONDA_PY = $projectPython
$arguments = @((Join-Path $PSScriptRoot 'main.py'))
if ($SmokeTest) { $arguments += '--smoke-test' }
& $projectPython @arguments
exit $LASTEXITCODE
