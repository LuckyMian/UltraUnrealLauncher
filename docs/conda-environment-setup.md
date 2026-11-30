# Ultra Unreal Launcher Conda 环境部署

本文说明如何在另一台 Windows 设备上，为 Ultra Unreal Launcher 在当前工作区创建项目专用的 Conda 环境。环境目录固定为项目根目录下的 `.conda`。

## 1. 环境组成

当前工作区的 Python 环境由以下文件共同定义：

| 文件或目录 | 作用 |
| --- | --- |
| `.conda/` | 项目本地 Conda 环境目录，按设备分别创建，不提交到 Git |
| `setup.ps1` | 自动查找 Conda，创建 `.conda`，并安装项目依赖 |
| `requirements.txt` | Python 运行依赖，目前固定 `PySide6==6.10.2` |
| `environment.yml` | Conda 环境的声明文件，定义 Python 3.12、pip 及项目依赖 |
| `run.ps1` | 使用 `.conda\python.exe` 启动程序 |
| `run.cmd` | 双击启动 `run.ps1` 的入口 |

项目要求 Python 3.12。当前工作区实测解释器版本为 Python 3.12.16，PySide6 版本为 6.10.2。

`.conda` 是 Windows 本机环境文件，包含平台相关的二进制文件和本机路径，不要从其他设备复制，也不要提交到仓库。每台设备都应在自己的工作区重新创建。

## 2. 安装前提

在目标设备准备以下工具：

- Windows PowerShell
- Git
- Miniconda 或 Anaconda
- 能访问 Conda 仓库和 Python 依赖源的网络

安装 Miniconda 后，建议打开新的 PowerShell 验证：

```powershell
conda --version
```

如果 `conda` 没有加入 `PATH`，可以在当前 PowerShell 中指定 `conda.exe` 的完整路径。下面的路径按实际安装位置修改：

```powershell
$env:CONDA_EXE = 'C:\Users\<用户名>\miniconda3\Scripts\conda.exe'
& $env:CONDA_EXE --version
```

也可以直接使用 Miniconda Prompt 执行后续命令。

## 3. 推荐部署方式

### 3.1 获取项目并进入工作区

```powershell
git clone <项目仓库地址>
Set-Location UltraUnrealLauncher
```

如果项目已经存在，只需进入项目根目录：

```powershell
Set-Location 'F:\code\UltraUnrealLauncher'
```

后续命令必须从包含 `setup.ps1`、`requirements.txt` 和 `main.py` 的项目根目录执行。

### 3.2 创建 `.conda` 并安装依赖

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
```

脚本会执行以下操作：

1. 查找 `CONDA_EXE`、`PATH` 以及用户目录下常见位置的 `conda.exe`。
2. 在项目根目录创建 `.conda` 前缀环境。
3. 安装 Python 3.12 和 pip。
4. 使用项目环境内的 Python 执行 `pip install -r requirements.txt`。
5. 为当前脚本进程设置 `WB_CONDA_PY_ENV` 和 `WB_CONDA_PY`。

脚本可以重复执行。环境已经存在时会跳过创建步骤，并重新检查和安装 `requirements.txt` 中声明的依赖。

### 3.3 验证环境

```powershell
$projectPython = Join-Path (Get-Location) '.conda\python.exe'

& $projectPython -V
& $projectPython -c "import PySide6; print('PySide6', PySide6.__version__)"
& $projectPython -m pip check
```

预期结果包括：

- Python 版本为 3.12.x
- PySide6 版本为 6.10.2
- `pip check` 没有报告依赖冲突

### 3.4 验证启动器和插件加载

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1 -SmokeTest
```

成功时会输出：

```text
GUI smoke test: PASS
```

也可以直接运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1
```

或双击 `run.cmd`。

## 4. 手动创建方式

当需要逐步排查 `setup.ps1` 时，可以直接使用 Conda 前缀创建方式。该方式不要求激活环境，所有安装操作都明确调用 `.conda\python.exe`。

```powershell
$projectRoot = (Get-Location).Path
$projectPrefix = Join-Path $projectRoot '.conda'
$projectPython = Join-Path $projectPrefix 'python.exe'

conda create --prefix $projectPrefix python=3.12 pip -y
& $projectPython -m pip install -r (Join-Path $projectRoot 'requirements.txt')
```

如果 `conda` 不在 `PATH`，将上面命令中的 `conda` 替换为 `& $env:CONDA_EXE`：

```powershell
& $env:CONDA_EXE create --prefix $projectPrefix python=3.12 pip -y
& $projectPython -m pip install -r (Join-Path $projectRoot 'requirements.txt')
```

创建完成后，使用下面的命令确认前缀位置和解释器：

```powershell
Test-Path -LiteralPath $projectPython
& $projectPython -V
```

## 5. 使用 `environment.yml`

`environment.yml` 保留了项目的 Conda 声明，适合需要用环境文件统一管理的场景。执行时应从项目根目录运行，并指定 `.conda` 前缀：

```powershell
conda env create --prefix .\.conda -f .\environment.yml
```

环境已经存在时，可以更新声明：

```powershell
conda env update --prefix .\.conda -f .\environment.yml
```

更新后仍建议明确用项目解释器安装并检查依赖：

```powershell
$projectPython = Join-Path (Get-Location) '.conda\python.exe'
& $projectPython -m pip install -r .\requirements.txt
& $projectPython -m pip check
```

日常新设备部署优先使用 `setup.ps1`，因为它直接复用了项目当前启动流程，并固定使用工作区根目录下的 `.conda`。

## 6. 环境变量与解释器使用规则

`setup.ps1` 和 `run.ps1` 会在当前进程中设置：

| 变量 | 值 |
| --- | --- |
| `WB_CONDA_PY_ENV` | 项目根目录下的 `.conda` |
| `WB_CONDA_PY` | `.conda\python.exe` 的完整路径 |

这些变量用于工具链解析和当前进程调用，不需要把本机路径写入项目代码、`.env` 或版本控制配置。换盘符或换设备时不需要修改源码。

运行项目命令时，始终显式使用项目解释器：

```powershell
$projectPython = Join-Path (Get-Location) '.conda\python.exe'
& $projectPython script.py
& $projectPython -m pip install <package>
& $projectPython -m pytest -q
```

不要使用系统 Python 或其他 Conda 环境中的裸 `python`、`pip` 执行项目命令。项目启动脚本会自行使用 `.conda\python.exe`，不依赖终端是否执行过 `conda activate`。

## 7. 更新项目依赖

新增或升级运行依赖时：

1. 修改 `requirements.txt` 并写明版本约束。
2. 同步确认 `environment.yml` 中的 pip 依赖声明。
3. 在当前工作区重新执行安装：

```powershell
$projectPython = Join-Path (Get-Location) '.conda\python.exe'
& $projectPython -m pip install -r .\requirements.txt
& $projectPython -m pip check
```

只为本机临时调试安装的工具不要写入项目依赖文件。

## 8. 常见问题

### 找不到 Conda

确认 Miniconda 或 Anaconda 已安装。可以使用 Miniconda Prompt，或在当前 PowerShell 指定：

```powershell
$env:CONDA_EXE = 'C:\Users\<用户名>\miniconda3\Scripts\conda.exe'
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
```

### PowerShell 禁止执行脚本

只对本次执行绕过策略：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
```

### `python` 或 `pip` 指向了错误环境

打印实际解释器路径和版本：

```powershell
$projectPython = Join-Path (Get-Location) '.conda\python.exe'
(Get-Command $projectPython).Source
& $projectPython -c "import sys; print(sys.executable); print(sys.version)"
& $projectPython -m pip --version
```

安装依赖时使用 `& $projectPython -m pip ...`，不要单独执行 `pip ...`。

### `.conda` 不完整或创建中断

先确认 `.conda\python.exe` 是否存在：

```powershell
Test-Path -LiteralPath '.\.conda\python.exe'
```

如果环境创建过程被中断，先关闭正在使用该环境的程序，再按本机维护流程清理不完整的 `.conda`，然后重新执行 `setup.ps1`。不要把其他设备的 `.conda` 目录复制过来替代重建。

### 依赖安装失败

确认网络可以访问依赖源，并记录失败命令和退出码。网络恢复后重新执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
```

脚本会复用已有环境并再次安装 `requirements.txt` 中的依赖。
