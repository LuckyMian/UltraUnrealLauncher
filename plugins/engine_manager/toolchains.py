"""发现本机 MSVC，并按引擎自带规则优先选择已验证的工具链。"""

import ctypes
import json
import os
from pathlib import Path
import re
import subprocess


def version_tuple(value):
    if not re.fullmatch(r'\d+\.\d+\.\d+', value):
        raise ValueError(f'无效 MSVC 版本：{value}')
    return tuple(map(int, value.split('.')))


def file_version(executable):
    """UBT 使用 cl.exe 的产品版本；它可能不同于安装目录的版本。"""
    if os.name != 'nt':
        return executable.parents[3].name
    from ctypes import wintypes
    api = ctypes.WinDLL('version', use_last_error=True)
    api.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    api.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    api.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                  ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    size = api.GetFileVersionInfoSizeW(str(executable), None)
    if not size:
        raise ValueError(f'无法读取编译器版本：{executable}')
    buffer = ctypes.create_string_buffer(size)
    pointer, length = ctypes.c_void_p(), wintypes.UINT()
    if not api.GetFileVersionInfoW(str(executable), 0, size, buffer) or not api.VerQueryValueW(
            buffer, '\\', ctypes.byref(pointer), ctypes.byref(length)):
        raise ValueError(f'无法读取编译器版本：{executable}')
    fields = ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD))
    return f'{fields[4] >> 16}.{fields[4] & 65535}.{fields[5] >> 16}'


def msvc_roots():
    roots = []
    installer = Path(os.environ.get('ProgramFiles(x86)', 'C:/Program Files (x86)')) / 'Microsoft Visual Studio/Installer/vswhere.exe'
    if installer.is_file():
        result = subprocess.run([str(installer), '-all', '-products', '*', '-format', 'json', '-utf8'],
                                capture_output=True, timeout=15,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode == 0:
            roots.extend(Path(row['installationPath']) / 'VC/Tools/MSVC'
                         for row in json.loads(result.stdout.decode('utf-8-sig')))
    # 包含用户指定的 VS2022 Community 路径，也覆盖其它 edition、VS2019 及 VS2026 (18)。
    for variable, default in (('ProgramFiles', 'C:/Program Files'),
                              ('ProgramFiles(x86)', 'C:/Program Files (x86)')):
        base = Path(os.environ.get(variable, default)) / 'Microsoft Visual Studio'
        for year in ('2019', '2022', '18', '2026'):
            if (base / year).is_dir():
                roots.extend(path / 'VC/Tools/MSVC' for path in (base / year).iterdir() if path.is_dir())
    return list(dict.fromkeys(path.resolve() for path in roots))


_COMPILER_YEAR_MAP = {
    '2019': 'VisualStudio2019',
    '2022': 'VisualStudio2022',
    '18': 'VisualStudio2026',
    '2026': 'VisualStudio2026',
}


def discover_toolchains(roots=None):
    result = []
    for root in msvc_roots() if roots is None else roots:
        root = Path(root)
        if not root.is_dir():
            continue
        # 安装宿主版本与 toolset 版本分别记录，v142 可安装在 VS2022 内；VS2026 默认安装目录名为 18。
        year = root.parents[3].name
        compiler_name = _COMPILER_YEAR_MAP.get(year)
        if not compiler_name:
            continue
        for folder in root.iterdir():
            if not folder.is_dir() or not re.fullmatch(r'14\.\d+\.\d+', folder.name):
                continue
            compiler = next((folder / f'bin/{host}/x64/cl.exe' for host in ('Hostx64', 'Hostx86')
                             if (folder / f'bin/{host}/x64/cl.exe').is_file()), None)
            if compiler is None or not (compiler.parent / 'link.exe').is_file() or not (
                    folder / 'include/vcruntime.h').is_file() or not (folder / 'lib/x64/libcmt.lib').is_file():
                continue
            actual = file_version(compiler)
            version_tuple(actual)
            result.append({'path': str(folder.resolve()), 'family': folder.name,
                           'version': actual, 'compiler': compiler_name})
    return result


def engine_policy(engine, version):
    key = tuple(map(int, version.split('.')[:2]))
    if key == (4, 27) or key == (5, 0):
        preferred = ['14.29.30133-14.29.99999']
    elif key == (5, 1):
        preferred = ['14.29.30133-14.29.99999', '14.33.31629-14.33.99999']
    elif key in ((5, 2), (5, 3)):
        preferred = ['14.34.31933-14.34.99999']
    elif key in ((5, 4), (5, 5), (5, 6)):
        preferred = ['14.38.33130-14.38.99999']
    elif key == (5, 7):
        preferred = ['14.44.35214-14.44.99999', '14.38.33130-14.38.99999']
    else:
        raise ValueError(f'UE {version} 尚无已核实的 MSVC 选择规则，请先核对该引擎的工具链要求。')
    policy = {'preferred': preferred,
              'minimum': min((item.split('-')[0] for item in preferred), key=version_tuple), 'banned': [],
              'source': '已核实版本对照（保守选择已验证系列）'}
    config = Path(engine) / 'Engine/Config/Windows/Windows_SDK.json'
    if config.is_file():
        # Epic 的 SDK 文件为 JSONC，允许行注释和尾逗号。
        text = re.sub(r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*.*?\*/',
                      lambda match: match[0] if match[0].startswith('"') else '',
                      config.read_text(encoding='utf-8-sig'), flags=re.S)
        data = json.loads(re.sub(r',\s*([}\]])', r'\1', text))
        policy.update(preferred=data['PreferredVisualCppVersions'],
                      minimum=data['MinimumVisualCppVersion'], banned=data.get('BannedVisualCppVersions', []),
                      source=str(config))
        # 5.7 明确允许 14.38；首选 14.44 缺失时仍可使用已验证的 14.38。
        if key == (5, 7):
            policy['preferred'] = [*policy['preferred'], '14.38.33130-14.38.99999']
    elif key == (5, 1):
        config = Path(engine) / 'Engine/Source/Programs/UnrealBuildTool/Platform/Windows/MicrosoftPlatformSDK.Versions.cs'
        if config.is_file():
            text = config.read_text(encoding='utf-8-sig')
            section = re.search(r'PreferredVisualCppVersions\s*=.*?\{(.*?)\};', text, re.S)
            if section:
                policy['preferred'] = ['-'.join(pair) for pair in re.findall(
                    r'VersionNumberRange.Parse\("([\d.]+)",\s*"([\d.]+)"\)', section[1])]
                policy['source'] = str(config)
    return policy


def in_range(version, limits):
    low, high = limits.split('-')
    return version_tuple(low) <= version_tuple(version) <= version_tuple(high)


def select_toolchain(engine, version, toolchains=None):
    policy = engine_policy(engine, version)
    installed = discover_toolchains() if toolchains is None else toolchains
    compatible = [item for item in installed
                  if version_tuple(item['version']) >= version_tuple(policy['minimum'])
                  and not any(in_range(item['version'], banned) for banned in policy['banned'])]
    for preferred in policy['preferred']:
        matches = [item for item in compatible if in_range(item['version'], preferred)]
        if matches:
            selected = max(matches, key=lambda item: (version_tuple(item['version']), item['compiler']))
            return {**selected, 'policy': policy}
    found = '、'.join(f"{item['family']}（编译器 {item['version']}）" for item in installed) or '未发现完整的 x64 C++ 工具链'
    required = '、'.join(policy['preferred'])
    if version.startswith(('4.27.', '5.0.')):
        component = 'MSVC v142 - VS 2019 C++ x64/x86 生成工具 (v14.29)'
    elif version.startswith('5.1.'):
        component = 'MSVC v142 (v14.29) 或 MSVC v143 (v14.33) C++ x64/x86 生成工具'
    else:
        component = '对应版本的 MSVC v143 C++ x64/x86 生成工具'
    raise ValueError(f'UE {version} 缺少符合本启动器已验证规则的 MSVC。\n需要：{required}\n本机：{found}\n'
                     f'请打开 Visual Studio Installer → 修改 → 单个组件，安装 {component}，并确认已安装 Windows SDK，然后重试。\n'
                     f'工具链目录：' + '；'.join(map(str, msvc_roots())))
