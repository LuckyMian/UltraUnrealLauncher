$ErrorActionPreference = 'Stop'
$condaCommand = Get-Command conda -ErrorAction SilentlyContinue
$condaExe = $env:CONDA_EXE
if (-not $condaExe -and $condaCommand) { $condaExe = $condaCommand.Source }
if (-not $condaExe) {
    foreach ($candidate in @(
        (Join-Path $env:USERPROFILE 'miniconda3\Scripts\conda.exe'),
        (Join-Path $env:USERPROFILE 'anaconda3\Scripts\conda.exe')
    )) {
        if (Test-Path -LiteralPath $candidate) { $condaExe = $candidate; break }
    }
}
if (-not $condaExe) { throw '未找到 conda，请安装 Miniconda 后重试。' }
$projectPrefix = Join-Path $PSScriptRoot '.conda'
$projectPython = Join-Path $projectPrefix 'python.exe'
if (-not (Test-Path -LiteralPath $projectPython)) {
    & $condaExe create --prefix $projectPrefix python=3.12 pip -y
    if ($LASTEXITCODE -ne 0) { throw "conda 创建失败，退出码：$LASTEXITCODE" }
}
$env:WB_CONDA_PY_ENV = $projectPrefix
$env:WB_CONDA_PY = $projectPython
& $projectPython -m pip install -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw "依赖安装失败，退出码：$LASTEXITCODE" }
Write-Host '环境已就绪，运行 run.cmd 即可启动窗口。'
