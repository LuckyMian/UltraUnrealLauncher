@echo off
setlocal EnableExtensions
chcp 65001 >nul

set "NO_PAUSE=0"
set "USE_OFFICIAL=0"
:parse_args
if "%~1"=="" goto :args_done
if /I "%~1"=="--no-pause" set "NO_PAUSE=1"
if /I "%~1"=="--official" set "USE_OFFICIAL=1"
shift
goto :parse_args
:args_done

set "ROOT_DIR=%~dp0"
if "%ROOT_DIR:~-1%"=="\" set "ROOT_DIR=%ROOT_DIR:~0,-1%"

set "CONDA_ENV=%ROOT_DIR%\.conda"
set "PROJECT_PYTHON=%CONDA_ENV%\python.exe"
set "REQ_FILE=%ROOT_DIR%\requirements.txt"
set "SETUP_PS1=%ROOT_DIR%\setup.ps1"

set "ALIYUN_URL=https://mirrors.aliyun.com/pypi/simple/"
set "ALIYUN_HOST=mirrors.aliyun.com"
set "TUNA_URL=https://pypi.tuna.tsinghua.edu.cn/simple"
set "TUNA_HOST=pypi.tuna.tsinghua.edu.cn"

echo ========================================================
echo   UltraUnrealLauncher 一键安装 / 补全 Python 依赖包
echo ========================================================
echo 项目目录: %ROOT_DIR%
echo.

if not exist "%REQ_FILE%" (
    echo [错误] 未找到依赖清单文件: %REQ_FILE%
    set "EXIT_CODE=1"
    goto :finish
)

if not exist "%PROJECT_PYTHON%" (
    echo [提示] 未检测到项目 .conda 环境，正在调用 setup.ps1 创建环境并安装依赖...
    echo.
    if not exist "%SETUP_PS1%" (
        echo [错误] 未找到 %SETUP_PS1%，无法自动创建 .conda 环境。
        set "EXIT_CODE=1"
        goto :finish
    )
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SETUP_PS1%"
    if errorlevel 1 (
        echo.
        echo [错误] setup.ps1 执行失败，请检查是否已安装 Miniconda 或网络状态。
        set "EXIT_CODE=1"
        goto :finish
    )
    goto :verify
)

set "WB_CONDA_PY_ENV=%CONDA_ENV%"
set "WB_CONDA_PY=%PROJECT_PYTHON%"

echo [1/2] 正在使用项目 Python 安装 requirements.txt 中的依赖...
echo Python: %PROJECT_PYTHON%
echo.

if "%USE_OFFICIAL%"=="1" goto :install_official

if defined PIP_INDEX_URL (
    echo 使用环境变量指定的镜像源: %PIP_INDEX_URL%
    "%PROJECT_PYTHON%" -m pip install -r "%REQ_FILE%"
    if not errorlevel 1 goto :verify
    echo.
    echo [警告] 指定镜像源安装失败，尝试切换国内镜像源重试...
)

echo [源 1/3] 尝试使用阿里云 PyPI 镜像源...
"%PROJECT_PYTHON%" -m pip install -r "%REQ_FILE%" -i "%ALIYUN_URL%" --trusted-host "%ALIYUN_HOST%"
if not errorlevel 1 goto :verify

echo.
echo [警告] 阿里云镜像源安装失败，尝试清华大学 PyPI 镜像源...
echo [源 2/3] 尝试使用清华大学 PyPI 镜像源...
"%PROJECT_PYTHON%" -m pip install -r "%REQ_FILE%" -i "%TUNA_URL%" --trusted-host "%TUNA_HOST%"
if not errorlevel 1 goto :verify

echo.
echo [警告] 国内镜像源安装失败，正在回退到默认官方 PyPI 源重试...
echo.

:install_official
echo [源 3/3] 尝试使用默认官方 PyPI 源...
"%PROJECT_PYTHON%" -m pip install -r "%REQ_FILE%"
if errorlevel 1 (
    echo.
    echo [错误] 依赖安装失败！请检查网络连接、代理设置或上方错误信息。
    set "EXIT_CODE=1"
    goto :finish
)

:verify
echo.
echo [2/2] 正在校验关键依赖模块...
"%PROJECT_PYTHON%" -c "import PySide6, qframelesswindow, alibabacloud_oss_v2, boto3, websockets; print('[OK] PySide6, qframelesswindow, alibabacloud_oss_v2, boto3, websockets 全部导入成功')"
if errorlevel 1 (
    echo [错误] 依赖校验失败，请检查上方输出。
    set "EXIT_CODE=1"
    goto :finish
)

echo.
echo ========================================================
echo   依赖已全部安装并校验通过！现在可运行 run.cmd 启动。
echo ========================================================
set "EXIT_CODE=0"

:finish
if "%NO_PAUSE%"=="0" (
    echo.
    pause
)
exit /b %EXIT_CODE%
