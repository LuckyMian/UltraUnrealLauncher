"""BuildPlugin 不透传 CompilerVersion，以可恢复的临时 UBT 配置固定版本。

串行锁覆盖整个构建。日志和恢复记录写入本机用户目录，worker 被杀后由窗口恢复；
启动下一次任务时也先恢复遗留记录。已有 XML 按原始字节恢复。
"""

import base64
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import xml.etree.ElementTree as ET


NAMESPACE = 'https://www.unrealengine.com/BuildConfiguration'


def locations():
    personal = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, personal) != 0:
        raise RuntimeError('无法定位用户文档目录，不能安全设置 UBT 工具链。')
    target = Path(personal.value) / 'Unreal Engine/UnrealBuildTool/BuildConfiguration.xml'
    state = Path(os.environ['LOCALAPPDATA']) / 'UltraUnrealLauncher/toolchain-config'
    return target, state


@contextmanager
def config_lock(state):
    import msvcrt
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'lock').open('a+b') as handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError('已有插件编译正在使用 MSVC 配置，请等待其完成或取消后重试。') from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def atomic_write(target, data):
    temporary = target.with_name(target.name + '.uul-tmp')
    with temporary.open('wb') as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)


def restore(state):
    record = state / 'restore.json'
    if not record.is_file():
        return
    data = json.loads(record.read_text(encoding='utf-8'))
    target = Path(data['target'])
    original = base64.b64decode(data['original']) if data['original'] is not None else None
    current = target.read_bytes() if target.exists() else None
    replacement = base64.b64decode(data['replacement'])
    if current != original and current != replacement:
        raise RuntimeError(f'构建期间 UBT 配置被其它程序修改，已保留现场。请根据 {record} 手动恢复 {target} 后重试。')
    if current != original:
        if original is None:
            target.unlink()
        else:
            atomic_write(target, original)
    record.unlink()


def recover_config(expected_pid=None):
    """只在没有活跃构建时恢复；调用方显示其它恢复错误。"""
    _, state = locations()
    if not (state / 'restore.json').exists():
        return
    if expected_pid is not None:
        data = json.loads((state / 'restore.json').read_text(encoding='utf-8'))
        if data.get('pid') != expected_pid:
            return
    with config_lock(state):
        restore(state)


@contextmanager
def pinned_toolchain(toolchain, version, paths=None):
    target, state = locations() if paths is None else paths
    with config_lock(state):
        restore(state)
        original = target.read_bytes() if target.exists() else None
        ET.register_namespace('', NAMESPACE)
        root = ET.fromstring(original) if original is not None else ET.Element(f'{{{NAMESPACE}}}Configuration')
        if root.tag != f'{{{NAMESPACE}}}Configuration':
            raise ValueError(f'UBT 配置命名空间无效：{target}')
        windows = root.find(f'{{{NAMESPACE}}}WindowsPlatform')
        if windows is None:
            windows = ET.SubElement(root, f'{{{NAMESPACE}}}WindowsPlatform')
        values = {'Compiler': toolchain['compiler'], 'CompilerVersion': toolchain['version']}
        if tuple(map(int, version.split('.')[:2])) >= (5, 4):
            values.update(ToolchainVersion=toolchain['version'], ToolChain=toolchain['compiler'])
        for name, value in values.items():
            node = windows.find(f'{{{NAMESPACE}}}{name}')
            if node is None:
                node = ET.SubElement(windows, f'{{{NAMESPACE}}}{name}')
            node.text = value
        replacement = ET.tostring(root, encoding='utf-8', xml_declaration=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = {'target': str(target), 'pid': os.getpid(),
                'original': base64.b64encode(original).decode() if original is not None else None,
                'replacement': base64.b64encode(replacement).decode()}
        record = state / 'restore.json'
        atomic_write(record, json.dumps(data).encode('utf-8'))
        try:
            atomic_write(target, replacement)
            yield
        finally:
            restore(state)
