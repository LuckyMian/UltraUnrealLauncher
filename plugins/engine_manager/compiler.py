"""独立宿主编译：源码副本与输出隔离，原安装目录保持原样。"""

import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

try:
    from .installer import validate_plugin
    from .installed_plugins import read_descriptor
    from .backups import engine_version
    from .toolchains import select_toolchain
    from .toolchain_config import pinned_toolchain, recover_config
except ImportError:
    from installer import validate_plugin
    from installed_plugins import read_descriptor
    from backups import engine_version
    from toolchains import select_toolchain
    from toolchain_config import pinned_toolchain, recover_config


def validate_source(selected):
    plan = validate_plugin(selected)
    root = Path(plan['source'])
    modules = read_descriptor(root / (plan['id'] + '.uplugin')).get('Modules', [])
    if not modules:
        raise ValueError('这是内容插件，没有 C++ 模块需要编译。')
    for module in modules:
        folder = root / 'Source' / module['Name']
        if not (folder / (module['Name'] + '.Build.cs')).is_file() or not any(
                path.is_file() for pattern in ('*.cpp', '*.cc', '*.cxx', '*.c') for path in folder.rglob(pattern)):
            raise ValueError(f"模块 {module['Name']} 缺少 Build.cs 或 C++ 实现源码；仅有 DLL 无法重新编译。")
    return plan


def automation_command(engine):
    engine = Path(engine).resolve()
    folder = engine / 'Engine/Binaries/DotNET'
    legacy = folder / 'AutomationTool.exe'
    if legacy.is_file():
        return [str(legacy)]
    assembly = folder / 'AutomationTool/AutomationTool.dll'
    runtimes = list((engine / 'Engine/Binaries/ThirdParty/DotNet').glob('**/dotnet.exe'))
    runtimes.sort(key=lambda p: p.parts, reverse=True)
    if not assembly.is_file() or not runtimes:
        raise ValueError('未找到预编译 AutomationTool 或引擎自带 dotnet。请先修复引擎；源码版需先构建 AutomationTool。')
    return [str(runtimes[0]), str(assembly)]


def protect_process_tree():
    """worker 退出或被强制结束时，Windows Job 自动结束所有构建子进程。"""
    if os.name != 'nt':
        return None
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [('ProcessTime', ctypes.c_int64), ('JobTime', ctypes.c_int64),
                    ('Flags', wintypes.DWORD), ('Min', ctypes.c_size_t), ('Max', ctypes.c_size_t),
                    ('Count', wintypes.DWORD), ('Affinity', ctypes.c_size_t),
                    ('Priority', wintypes.DWORD), ('Scheduling', wintypes.DWORD)]

    class IO(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in ('ReadOps', 'WriteOps', 'OtherOps', 'Read', 'Write', 'Other')]

    class Extended(ctypes.Structure):
        _fields_ = [('Basic', Basic), ('IO', IO), ('ProcessMemory', ctypes.c_size_t),
                    ('JobMemory', ctypes.c_size_t), ('PeakProcess', ctypes.c_size_t), ('PeakJob', ctypes.c_size_t)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    info = Extended()
    info.Basic.Flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) or not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
        raise ctypes.WinError(ctypes.get_last_error())
    return job  # 故意保持句柄到 worker 退出，不设置可继承。


def build_plugin(engine, selected, build_root, notify=print):
    plan = validate_source(selected)
    version = engine_version(engine)
    source = Path(plan['source']).resolve()
    base = Path(build_root).resolve()
    if base.is_relative_to(source) or base.is_relative_to(Path(engine).resolve()):
        raise ValueError('构建目录不能位于源插件或引擎目录内。')
    recover_config()
    toolchain = select_toolchain(engine, version)
    command = automation_command(engine)
    run = base / version / uuid4().hex
    run.mkdir(parents=True, exist_ok=False)
    package = run / 'Package'
    copied = run / 'Source' / plan['id']
    metadata = {'engine': str(Path(engine).resolve()), 'engine_version': version,
                'source': str(source), 'package': str(package), 'status': 'running', 'toolchain': toolchain}
    record = run / 'build.json'
    record.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')
    notify(f'构建目录：{run}', flush=True)
    with (run / 'build.log').open('w', encoding='utf-8') as log:
        try:
            selection = (f"UE {version} → {toolchain['compiler']} / MSVC {toolchain['version']} "
                         f"（目录 {toolchain['family']}）\n工具链路径：{toolchain['path']}\n"
                         f"选择依据：{toolchain['policy']['source']}")
            log.write(selection + '\n')
            log.flush()
            notify(selection, flush=True)
            def ignore_generated(folder, names):
                ignored = {name for name in names if name in {'Intermediate', '.git'}}
                if Path(folder) == source / 'Binaries/Win64':
                    ignored.update(name for name in names if name.endswith('.modules') or
                                   name.startswith(('UnrealEditor-', 'UE4Editor-')))
                return ignored
            shutil.copytree(source, copied, ignore=ignore_generated)
            command += ['BuildPlugin', '-Plugin=' + str(copied / (plan['id'] + '.uplugin')),
                        '-Package=' + str(package), '-TargetPlatforms=Win64', '-Unattended', '-UTF8Output']
            if version.startswith('4.27.'):
                # 只禁止 BuildPlugin 给游戏目标追加 -2017；实际 VS 宿主由 XML 指定。
                command.append('-VS2019')
            notify('执行：' + subprocess.list2cmdline(command), flush=True)
            env = dict(os.environ, DOTNET_CLI_UI_LANGUAGE='en', DOTNET_NOLOGO='1')
            with pinned_toolchain(toolchain, version), subprocess.Popen(command, cwd=Path(engine) / 'Engine', env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
                for line in iter(process.stdout.readline, b''):
                    try:
                        text = line.decode('utf-8-sig').rstrip()
                    except UnicodeDecodeError:
                        text = line.decode('mbcs' if os.name == 'nt' else 'utf-8', errors='replace').rstrip()
                    log.write(text + '\n')
                    log.flush()
                    notify(text, flush=True)
                code = process.wait()
            if code:
                raise RuntimeError(f'AutomationTool 退出码 {code}，详见 {run / "build.log"}')
            if not list((package / 'Binaries/Win64').glob('*.dll')) or not list((package / 'Binaries/Win64').glob('*.modules')):
                raise RuntimeError('构建未生成 Win64 DLL 和 .modules；请检查模块的平台与目标限制。')
            metadata['status'] = 'succeeded'
            notify(f'编译成功：{package}\n编译窗口将自动安装到当前引擎并刷新插件状态。', flush=True)
            return str(package)
        except Exception as exc:
            metadata.update(status='failed', error=str(exc))
            raise
        finally:
            record.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    try:
        job_handle = protect_process_tree()
        package = build_plugin(*sys.argv[1:4])
        print('UUL_BUILD_RESULT=' + json.dumps({'package': package}, ensure_ascii=True), flush=True)
    except Exception as exc:
        print(f'编译失败：{exc}', flush=True)
        sys.exit(1)
