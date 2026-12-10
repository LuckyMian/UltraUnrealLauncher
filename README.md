# Ultra Unreal Launcher

使用 Python 3.12 与 PySide6 开发的 UE 启动器。主程序只负责窗口外壳、插件加载和导航，业务功能统一以独立插件开发。支持通过 Windows 工程关联打开 UE 项目；登录功能尚未接入。

## 新电脑部署（Windows）

详细的 .conda 创建、验证、手动部署和排错步骤见 [docs/conda-environment-setup.md](docs/conda-environment-setup.md)。

准备 Git、Node.js 20 或以上版本（含 npm）和 [Miniconda](https://docs.anaconda.com/miniconda/)。使用有权读取团队仓库的 GitHub 账号完成 Git 身份验证。

### 1. 同步 TeamAI 技能

尚未安装 TeamAI 时，在 PowerShell 执行以下命令。安装后如果找不到 `teamai`，重新打开 PowerShell。

```powershell
npm install -g teamai-cli@latest
teamai --version
```

首次加入本项目使用的 TeamAI 团队时，从 PowerShell 执行下面的初始化命令。`--scope user` 将 TeamAI 安装到当前用户范围，`--provider git` 使用已有的 Git 凭据。工具选择中选中 Codex 或实际使用的 AI 工具。

```powershell
teamai init https://github.com/LuckyMian/TeamAi-MianTeam.git --scope user --provider git
```

已初始化到该团队的电脑直接执行同步。初次部署和后续部署前都运行 `teamai pull`。

```powershell
teamai pull
teamai list skills
```

确认技能列表包含 `conda-python-env-skill`（conda 环境配置、重建和排错）。Codex 用户同步后可新开会话加载这些技能。

### 2. 获取项目并创建环境

在 Windows PowerShell 中执行以下命令。Miniconda 装在自定义目录时，可在 Miniconda Prompt 中进入项目目录后运行 `setup.ps1`，或先设置当前终端的 `CONDA_EXE` 指向 `conda.exe`。

```powershell
git clone https://github.com/LuckyMian/UltraUnrealLauncher.git
Set-Location UltraUnrealLauncher
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
```

`setup.ps1` 在项目根目录创建独立的 `.conda` 环境，安装 Python 3.12 和 `requirements.txt` 中的依赖。启动脚本会自动选用项目解释器，并在进程内设置 `WB_CONDA_PY_ENV` 和 `WB_CONDA_PY`。如需为其他工具注册用户级环境变量，按已同步的 `conda-python-env-skill` 中的 `setup_env.py --root` 流程操作。

### 3. 启动

双击 `run.cmd`，或在项目目录执行下面的命令。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1
```

启动后默认展示欢迎封面，可从封面模块入口或左侧菜单进入功能页面。点击左侧“首页”随时返回封面，切换时保留模块状态。

## 验证

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\run.ps1 -SmokeTest
```

验证会显示窗口、加载插件并逐个切换页面，成功后输出 `GUI smoke test: PASS` 并自动退出。

## 插件开发约定

启动时扫描项目下 `plugins/<插件目录>/__init__.py`，调用其中的 `create_plugin()`，无须在主程序注册插件。每个插件继承 `launcher.plugin_api.LauncherPlugin`：

- `info`：提供 `PluginInfo`，包含唯一 ID、名称、描述、版本和菜单排序值。
- `create_widget(context)`：返回一个 PySide6 `QWidget`，实现该插件的功能界面。
- `shutdown()`：可选，在主窗口关闭时释放线程、句柄等资源。
- `context.project_root` 提供项目根目录；`context.show_status()` 更新公共状态栏。
- 所有插件的表格和多列表头支持鼠标拖动列边界调整列宽；刷新数据和切换页面保留当前调整，内容超出时允许横向滚动。使用 `QHeaderView.Interactive` 并设置合理初始宽度，避免自动拉伸或持续按内容适配锁定列宽。

插件可以使用包内相对导入。页面创建一次，切换菜单保留当前页面状态。后续 SVN、Git、登录、UE 启动等功能均应放到各自插件中，主程序不导入具体业务插件。耗时任务应在插件后台线程执行。

当前包含 9 个独立插件，每个插件目录均维护独立版本号与 `README.md`（启动器内各插件标题下方也可直接点击版本号查看更新日志）：

| 插件 | 当前版本 | 功能 | 详细说明 |
| --- | --- | --- | --- |
| 硬件设备信息 | `v1.0` | 首次读取 CPU、显卡、内存、磁盘、主板、BIOS、UUID 和物理网卡并保存，后续使用缓存，支持手动刷新和一键复制全部报告 | [README.md](plugins/hardware_info/README.md) |
| 引擎管理 | `v1.1` | 自动扫描 Unreal Engine 版本和安装路径，支持手动添加、持久保存及移除手动记录，双击引擎查看、安装、备份、还原和编译额外插件 | [README.md](plugins/engine_manager/README.md) |
| 工程管理 | `v1.0` | 合并 UE / Epic 本机记录和已知目录中的工程，支持搜索、手动添加、持久移除、恢复、编译工程、清理二进制、管理工程插件及检查项目 SVN | [README.md](plugins/project_manager/README.md) |
| 自动打包（AutoPack） | `v1.8` | 0–11 严格串行有序步骤列表自动化打包编排（含步骤 0 硬盘前置检查、实时同步 OSS 预设、按 OSS 存储目标执行发布及步骤 11 项目瘦身），支持分阶段计时/双时间进度条/历史与首次耗时估算及 CSV 导出、逐步骤勾选跳过、启动前依赖校验弹窗、多配置方案新建/保存/导入导出及一键初始化预设 | [README.md](plugins/auto_pack/README.md) |
| OSS 发布管理 | `v1.6` | UE 本地构建/Cook/分包（UnrealPak/IoStore，`FULL`/`COMPACT`/`PATCH`）、构建日志落盘至 UUL 日志目录、自定义工程名兼容、本地与云端（多吉云/阿里云 OSS）双选并行存储发布及项目空间瘦身 | [README.md](plugins/oss_publisher/README.md) |
| 版本控制 | `v1.2` | 统一管理本机 SVN/Git 工具环境、混管 SVN/Git 仓库清单、SVN「仅拉取不提交」状态、`.svn/tmp` 缺失自动修复与失败自愈重试、独立 SVN/Git 管理面板及 `.gitignore`/`svn:ignore` 规则初始化 | [README.md](plugins/vcs_manager/README.md) |
| 外观设置 | `v1.1` | 切换启动器深色/浅色主题皮肤、自定义字体、顶栏模式与右侧日志终端各级别配色及行高亮 | [README.md](plugins/appearance_settings/README.md) |
| Debug · 运行信息 | `v1.0` | 查看并刷新 Python、PySide6、操作系统和项目路径 | [README.md](plugins/debug_info/README.md) |
| Debug · 交互测试 | `v1.0` | 测试消息输入、发送计数、重置以及切换后的状态保留 | [README.md](plugins/debug_actions/README.md) |

加载失败的插件不会进入菜单，错误会显示在左下角悬浮提示，并写入 `logs/launcher.log`。插件是本地 Python 代码，仅安装可信插件；异常隔离不提供进程级沙箱。当前只支持启动时加载，增删插件后需重启。

硬件插件通过 Windows 自带 PowerShell 的 CIM 接口后台采集，无需额外依赖，超时为 30 秒。部分硬件字段由驱动或固件提供，读取不到时会标注；WMI 显存字段对 4 GiB 及以上显卡可能不准确。复制内容与页面报告一致，包含硬件序列号、UUID 和 MAC 地址。当前采集仅支持 Windows。

硬件报告保存在本机 `%LOCALAPPDATA%/UltraUnrealLauncher/hardware.json`，包含原始采集时间。首次无缓存或缓存损坏时自动采集；后续启动读取保存的报告，仅点击“刷新硬件信息”时重新获取并更新缓存。刷新失败继续显示上次结果；缓存保存失败会在页面提示。缓存不写入项目仓库，更换硬件后请手动刷新。

引擎管理在启动时自动扫描所有本机固定磁盘下的 `Program Files\Epic Games`、`Program Files (x86)\Epic Games`、`Epic Games` 的 `UE_*` 子目录，同时读取 Epic Launcher 安装记录和 UE 注册表路径。例如 `C:\Program Files\Epic Games\UE_5.7` 与 `F:\Program Files\Epic Games\UE_5.7` 均会被发现。同版本的不同安装保留为独立行，相同路径去重；版本优先读取 `Engine/Build/Build.version`，缺失时标明目录名推断。扫描在独立后台进程执行，30 秒超时可重试，不递归遍历整块磁盘。

自定义安装位置可在引擎管理页面输入路径或点击“浏览…”，选择包含 `Engine` 的引擎根目录（也兼容直接选择 `Engine` 目录）。需存在 `Engine/Binaries/Win64/UnrealEditor.exe` 或 `UE4Editor.exe`，支持源码编译版。手动路径保存在本机 `%LOCALAPPDATA%/UltraUnrealLauncher/engines.json`，重启保留；失效路径显示不可用，支持移除手动记录且不删除磁盘文件。自动扫描结果每次重新发现，不写入项目仓库。

双击引擎行打开该引擎的额外插件列表，显示插件名称、版本、作者、分类和安装路径，选中后查看描述与完整路径；支持刷新及鼠标拖动列宽。后台读取 `Engine/Plugins` 下的 `.uplugin`，遇到插件后不再遍历其内部资源目录。优先解析 `.egstore` 中的 Epic 引擎安装清单，以文件列表排除引擎自带插件及配套 Fab/Bridge，手动复制且 `Installed: false` 的插件也可识别。没有有效引擎安装清单时，按 Marketplace 目录、Installed/MarketplaceURL 标记及内置分类外的非官方插件推断；此时未标记且放入内置分类的手动插件可能遗漏，界面会标明识别方式。列表仅表示已安装，不代表某个 UE 项目已启用。扫描超时为 30 秒，关闭列表或启动器时终止后台任务。

插件列表的操作按钮在同一行排列；安装路径单行显示，拖宽列后自动展开，悬停和选中详情均可查看完整路径。每次刷新重新检查 Win64 编辑器所需模块的 `.modules` 清单与非空 DLL，状态为“没有编译”“正常”“纯Content”。缺少模块、清单损坏或插件与当前引擎的 `BuildId` 不一致均显示“没有编译”，原因见状态悬停与选中详情；无模块且声明 `CanContainContent` 的插件显示“纯Content”。二进制完整但缺少 `BuildId` 时显示“正常”，详情明确标注无法确认版本。此检查不验证 DLL 运行时依赖、游戏或其他平台目标。

在引擎插件列表中点击“添加插件…”并选择文件夹，将校验 `.uplugin`、模块源码/Win64 二进制或内容目录。支持自动定位单插件包装目录、误选的 Content/Source 等子目录，并按插件标识规范安装目录名；源文件保持不变。无法确定唯一插件、描述损坏或模块内容缺失时告警。后台先复制到暂存目录并再次校验，成功后才发布到 `Engine/Plugins/Marketplace/<插件标识>`，同名插件或已有目标目录不会被覆盖。添加成功后自动刷新，复制超时为 5 分钟；结构校验不代表编译或运行兼容性。手动测试样例和步骤见 [manual_test_plugins/README.md](manual_test_plugins/README.md)。

选中额外插件后点击“移除插件”，确认名称和安装路径后删除该插件目录，并自动刷新列表。后台会重新核对当前引擎、插件描述及额外插件识别结果；拒绝移除引擎自带项、插件父目录、引擎外路径或含目录链接的插件。移除不会删除最初用于添加的源目录；文件占用、权限或超时导致失败时会告警，失败可能已删除部分文件，应检查目录后重试。

选中额外插件后点击“备份插件”，将完整复制到启动器 Python 项目根目录的 `plugin_backups/<完整引擎版本>/<独立备份ID>/plugin`，同时保存 `backup.json`。JSON 记录原引擎路径、原插件路径及相对路径、插件名称/版本、引擎完整版本、UTC 备份时间和每个文件的 SHA-256 校验值；重复备份保留独立副本。暂存复制及校验成功后才发布备份，备份目录不纳入 Git。

点击“还原插件…”会扫描项目内所有引擎版本的备份，并允许选择具体备份。列表显示插件、插件版本、备份引擎完整版本、北京时间及原路径，支持拖动列宽。跨版本还原会提示备份版本、目标引擎版本及二进制兼容性，确认后才复制；例如可把 UE 4.27.2 的 VaRest 备份还原到 UE 5.1.1，再通过“编译插件…”使用目标引擎重新编译，必要时适配源码。还原前重新读取当前引擎版本并校验所有备份文件，然后安装到当前引擎的 `Engine/Plugins/Marketplace/<插件标识>`，不依赖原引擎是否还存在；已有同名插件不覆盖，应先移除再还原。还原保留备份，完成后自动刷新插件列表，不会自动编译。完整版本无法读取时明确报错，不用目录名猜测；损坏元数据在扫描时跳过并提示详情，文件损坏在还原时告警。备份/还原后台执行，超时为 5 分钟，关闭窗口会终止任务并清理暂存目录。

引擎插件列表中的“编译插件…”支持选择当前插件或外部源码插件文件夹，使用所选引擎的 AutomationTool `BuildPlugin` 自动创建临时宿主工程，独立编译 Editor 和 Win64 游戏二进制，用户无需准备 `.uproject`。需要完整 C++ 实现源码、Visual Studio C++ 工具链及 Windows SDK；仅 DLL 或内容插件不能重新编译，依赖原工程代码/外部库的插件需补齐依赖或回原工程编译。源码版引擎需先构建 AutomationTool。

编译前扫描 Visual Studio Installer 注册的安装及标准 VS2019/VS2022 路径，包含 `C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Tools\MSVC` 的各版本子目录。校验 x64 编译器、链接器、运行库头文件和库文件，以 `cl.exe` 产品版本判定（可能不同于目录名）。按所选引擎自动选择已验证的 MSVC 系列，并在日志及 `build.json` 记录实际版本、目录、VS 宿主和规则来源。缺失时在日志提示引擎版本、要求、本机已安装版本及 Installer 组件，停止构建且不复制源码。安装其它版本后直接重试即可，无需移除较新的 MSVC。

| UE 版本 | 启动器默认选择的已验证 MSVC 系列 |
| --- | --- |
| 4.27、5.0 | v142 / 14.29（VS2019 16.11） |
| 5.1 | 14.29，或 v143 / 14.33 |
| 5.2、5.3 | v143 / 14.34（VS2022 17.4） |
| 5.4、5.5、5.6 | v143 / 14.38（VS2022 17.8） |
| 5.7 | v143 / 14.44（VS2022 17.14），可回退到 14.38 |

此表为保守选择策略，不表示其它版本一定不兼容。优先读取当前引擎 `Engine/Config/Windows/Windows_SDK.json` 的首选、最低和禁用规则（如 UE5.4 可列出更多已验证系列）；UE5.1 也读取 UBT 源码中的首选范围。规则文件存在但损坏时直接报错，不静默忽略。未知 UE 版本要求先核实规则。核对来源：[Epic Visual Studio 配置文档](https://dev.epicgames.com/documentation/en-us/unreal-engine/setting-up-visual-studio-development-environment-for-cplusplus-projects-in-unreal-engine?application_version=5.7)、[UE5.6 文档](https://dev.epicgames.com/documentation/en-us/unreal-engine/setting-up-visual-studio-development-environment-for-cplusplus-projects-in-unreal-engine?application_version=5.6)，以及所选引擎内的 UBT/SDK 配置；VS 产品版本与 MSVC 工具集版本分别处理。

`BuildPlugin` 不直接透传 `CompilerVersion`；构建期间临时固定用户文档目录的 UBT `BuildConfiguration.xml`，完成或失败后按原始字节恢复，取消后由编译窗口恢复。使用进程锁避免启动器内并发改写，异常退出留下恢复记录时在下次构建前恢复；若其它程序修改了该配置则保留现场并提示手动处理，避免覆盖。构建期间请避免从其它软件同时启动使用同一用户配置的 UE 构建。UE4.27 另外传入 `-VS2019` 禁止游戏目标强制回退 VS2017，实际 VS 宿主仍按所选工具链设置，因此可使用 VS2022 内安装的 v142。

每次构建保存至项目根 `plugin_builds/<完整引擎版本>/<独立任务ID>/`：`Source` 为源码副本，`Package` 为生成的插件包，`build.log` 为实时日志，`build.json` 记录来源、引擎版本和结果。编译成功后自动安装到当前引擎，直接覆盖作为编译来源的旧插件，不弹确认、不创建插件备份。安装前检查构建记录、当前引擎和模块 BuildId，校验暂存副本后替换，安装成功后自动刷新插件列表。替换失败或窗口关闭导致安装中断时恢复尚未完成的目录替换；用于恢复的临时旧目录在安装完成后清理，源目录外的同名插件禁止替换。重新打开编译窗口会识别当前所选插件最近一次成功构建，可点击“安装编译结果”直接安装，不必重复编译；安装超时为 5 分钟。列表始终反映引擎安装目录中插件的实际状态，编译成功但安装失败时单独报告安装错误。支持实时查看日志、打开构建目录、取消及失败重试；关闭编译窗口或启动器会终止构建进程树，最长运行 2 小时。取消或强制结束时元数据可能仍标记 running，目录保留供排查，不代表成功。

工程管理自动读取 `%LOCALAPPDATA%/UnrealEngine/<版本>/Saved/Config/Windows[Editor]/EditorSettings.ini` 中的最近工程和创建目录，以及 Epic Launcher 的 `GameUserSettings.ini` 中的工程目录。扫描这些目录和系统文档目录下的 `Unreal Projects`，仅查找根目录及一级子目录中的 `.uproject`，不递归遍历磁盘。按规范化路径去重，展示工程名、EngineAssociation 对应版本、最近打开时间（将 UE 保存的 UTC 时间转换为北京时间 UTC+8）、来源及可用状态；自定义引擎 GUID 显示在悬停详情中。存在 `Saved/AutoScreenshot.png` 时显示缩略图。未被记录的目录可通过手动添加补充；失效或损坏工程显示不可用。

点击“浏览…”选择 `.uproject`，或输入文件路径/仅含一个 `.uproject` 的目录后点击“添加工程”。“从列表移除”对自动发现和手动添加的工程均有效，仅隐藏启动器列表项，刷新和重启后保留；不会删除磁盘文件或修改 UE / Epic 的最近工程。可重新添加单个工程取消隐藏，或点击“恢复已移除”恢复全部隐藏项（包括手动添加的工程）。本机记录保存在 `%LOCALAPPDATA%/UltraUnrealLauncher/projects.json`，不进入仓库。搜索支持名称、版本和路径；双击工程或点击“打开目录”打开工程文件夹。扫描和添加校验在后台独立进程执行，30 秒超时可重试，关闭页面所属启动器会终止任务；刷新和页面切换保留列宽。

右键工程行的菜单依次为“直接打开工程”“编译工程”“打开目录”“移除”；右键自动选中鼠标下的行，空白处不显示菜单。直接打开通过 Windows 的 `.uproject` 文件关联调用 UnrealVersionSelector / 对应编辑器，需要已配置正确的工程关联；双击仍然打开目录。工程文件不存在时禁用打开和编译，仍可移除列表记录。

“编译工程”打开独立编译窗口，点击“开始编译”构建 `Editor / Win64 / Development`，结果写入原工程 `Binaries` / `Intermediate`。默认根据 EngineAssociation 读取注册表引擎关联，再匹配 Epic / 安装目录扫描 / 手动引擎记录；缺失、无法识别的自定义关联或同版本多安装时提示明确选择引擎目录，不自动改写 `.uproject`。从工程 `Source/*.Target.cs` 查找声明 `TargetType.Editor` 的目标，多个目标时可手动填写名称；纯蓝图工程无需编译，只有源码插件但没有 C++ 工程目标时需先配置目标。构建复用引擎管理的引擎探测、MSVC 选择及 Windows Job 进程树保护，通过 UBT 命令行参数指定工具链，不修改全局 UBT 配置；需要完整引擎、C++ 工具链及 Windows SDK。构建前关闭对应工程编辑器。

编译窗口显示实时日志，支持失败后修改引擎/目标重试、取消及打开日志目录；同一工程只创建一个编译窗口。日志保存在 `logs/project_builds/<任务ID>/worker.log`，进入 UBT 阶段后另有 `build.log` 和包含命令、工具链及结果的 `build.json`。任务最多运行 2 小时，关闭窗口（含 Esc）或启动器时终止 worker 及其构建子进程；已生成的中间文件和日志保留。强制中断时 `build.json` 可能仍为 running，应结合窗口状态及日志判断。

编译窗口自动检查工程 `Plugins` 内的插件，显示“待编译数量 / 插件总数”及插件清单、源码可用性和原因；待编译统计仅包含启用且需要 Win64 Editor 模块的工程内插件，不包含引擎插件或外部插件目录。检查 `.modules`、非空 DLL 及引擎 BuildId，区分缺失二进制、版本不匹配、纯内容、未启用及版本待核实；描述损坏单独显示检查失败。切换引擎、编译结束和清理完成后刷新，也可手动刷新，表头支持拖动调整宽度。

“清空所有二进制文件”会先在后台列出当前工程根目录及工程内各插件的 `Binaries` 目录，在确认框展示目录、文件数、大小及缺少源码的插件告警。确认后永久删除这些目录（含各平台文件），不清理 `Intermediate`、源码、Content 或引擎安装目录。只有二进制或源码不完整的插件可能无法重新编译，需要重新安装；清理前关闭对应工程编辑器和其它构建任务。执行前重新生成白名单并核对确认结果，拒绝目录链接、重解析点和工程外目标；清理与本窗口编译互斥。检查/预览超时 30 秒，清理超时 5 分钟；关闭窗口停止后台操作，清理失败或中止可能已删除部分文件，应检查后刷新。

自动化集成测试（使用项目环境解释器）：

```powershell
& .\.conda\python.exe -m unittest discover -s tests -v
```

覆盖插件发现、相对导入、重复 ID、故障隔离、关闭清理、引擎扫描和手动路径持久化，以及各插件交互和页面切换。
