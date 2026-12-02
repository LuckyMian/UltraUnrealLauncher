"""将已完成的构建直接安装到当前引擎，支持替换中断恢复。"""

import json
from pathlib import Path
import shutil

try:
    from .backups import engine_version, inventory
    from .binary_status import binary_status, editor_manifest
    from .installed_plugins import read_descriptor, scan_installed_plugins, scan_project_plugins
    from .installer import (
        install_plugin, install_project_plugin, is_link, project_staging_path, staging_path, validate_plugin,
    )
except ImportError:
    from backups import engine_version, inventory
    from binary_status import binary_status, editor_manifest
    from installed_plugins import read_descriptor, scan_installed_plugins, scan_project_plugins
    from installer import (
        install_plugin, install_project_plugin, is_link, project_staging_path, staging_path, validate_plugin,
    )


def inspect_build(engine_path, package_path, build_root):
    engine = Path(engine_path).resolve()
    package = Path(package_path).resolve()
    base = Path(build_root).resolve()
    if not package.is_relative_to(base) or package.name != 'Package':
        raise ValueError('编译结果不在当前项目的构建目录内。')
    record = json.loads((package.parent / 'build.json').read_text(encoding='utf-8'))
    if (record.get('status') != 'succeeded' or Path(record['engine']).resolve() != engine
            or record['engine_version'] != engine_version(engine)
            or Path(record['package']).resolve() != package):
        raise ValueError('构建未成功或不属于当前引擎，请重新编译。')
    plan = validate_plugin(package)
    data = read_descriptor(package / (plan['id'] + '.uplugin'))
    info = editor_manifest(engine)
    status = binary_status(package, data, info)
    if not info[1] or status['status'] != '正常':
        raise ValueError('编译结果无法用于当前引擎：' + status['status_detail'])
    manifest = json.loads((package / 'Binaries/Win64' / (info[0] + '.modules')).read_text(encoding='utf-8-sig'))
    if manifest.get('BuildId') != info[1]:
        raise ValueError('编译结果 BuildId 与当前引擎不一致。')
    matches = [p for p in scan_installed_plugins(engine)['plugins'] if p['id'].casefold() == plan['id'].casefold()]
    if len(matches) > 1:
        raise ValueError('当前引擎存在多个同名插件，请先处理重复项。')
    target = Path(matches[0]['path']) if matches else engine / 'Engine/Plugins/Marketplace' / plan['id']
    if matches and Path(record['source']).resolve() != target.resolve():
        raise ValueError('同名插件不是本次编译的来源，不能直接替换。')
    return plan, target


def cleanup_build_install(engine_path, token):
    stage = staging_path(engine_path, token)
    if not stage.exists():
        return
    previous = stage / 'previous'
    if previous.exists():
        record = json.loads((stage / 'deployment.json').read_text(encoding='utf-8'))
        target = Path(record['target']).resolve()
        plugins = Path(engine_path).resolve() / 'Engine/Plugins'
        if target.resolve() == plugins or not target.resolve().is_relative_to(plugins):
            raise ValueError('更新恢复路径超出引擎插件目录，已保留暂存目录。')
        cursor = target
        while cursor != plugins:
            if is_link(cursor):
                raise ValueError('更新恢复路径包含链接，已保留暂存目录。')
            cursor = cursor.parent
        if not target.exists():
            previous.rename(target)
    # 只删除已验证的当前任务暂存目录，旧版已恢复或正式安装已完成。
    if stage.resolve().parent != (Path(engine_path).resolve() / 'Engine/Plugins/Marketplace').resolve():
        raise ValueError('更新暂存目录无效。')
    shutil.rmtree(stage)


def install_build(engine_path, package_path, build_root, token):
    plan, target = inspect_build(engine_path, package_path, build_root)
    engine = Path(engine_path).resolve()
    plugins = engine / 'Engine/Plugins'
    if target.resolve() == plugins or not target.resolve().is_relative_to(plugins):
        raise ValueError('更新目标必须是当前引擎内的独立插件。')
    cursor = target
    while cursor != plugins:
        if is_link(cursor):
            raise ValueError('更新目标路径包含链接。')
        cursor = cursor.parent
    if not target.exists():
        # 初次安装沿用全引擎同名检查，避免与自带插件重名。
        result = install_plugin(engine, package_path, token)
        return result
    stage = staging_path(engine, token)
    if stage.exists():
        raise ValueError('更新暂存目录已存在，请重新打开窗口后重试。')
    stage.mkdir(parents=True)
    try:
        copied = stage / 'plugin'
        shutil.copytree(plan['source'], copied)
        validate_plugin(copied)
        if inventory(copied) != inventory(Path(plan['source'])):
            raise ValueError('编译结果复制校验失败，未修改原插件。')
        # 复制完成后重新校验构建与目标，避免复制期间来源发生变化。
        _, current_target = inspect_build(engine, package_path, build_root)
        if current_target != target:
            raise ValueError('目标插件位置已变化，请刷新后重试。')
        (stage / 'deployment.json').write_text(json.dumps({'target': str(target)}), encoding='utf-8')
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.rename(stage / 'previous')
        try:
            copied.rename(target)
        except OSError:
            if (stage / 'previous').exists() and not target.exists():
                (stage / 'previous').rename(target)
            raise
    finally:
        cleanup_build_install(engine, token)
    return {'id': plan['id'], 'path': str(target)}


def inspect_project_build(project_path, engine_path, package_path, build_root):
    uproject = Path(project_path).expanduser().resolve()
    engine = Path(engine_path).resolve()
    package = Path(package_path).resolve()
    base = Path(build_root).resolve()
    if not package.is_relative_to(base) or package.name != 'Package':
        raise ValueError('编译结果不在当前项目的构建目录内。')
    record = json.loads((package.parent / 'build.json').read_text(encoding='utf-8'))
    if (record.get('status') != 'succeeded' or Path(record['engine']).resolve() != engine
            or record['engine_version'] != engine_version(engine)
            or Path(record['package']).resolve() != package):
        raise ValueError('构建未成功或不属于当前所选引擎，请重新编译。')
    plan = validate_plugin(package)
    data = read_descriptor(package / (plan['id'] + '.uplugin'))
    info = editor_manifest(engine)
    status = binary_status(package, data, info)
    if not info[1] or status['status'] != '正常':
        raise ValueError('编译结果无法用于当前引擎：' + status['status_detail'])
    manifest = json.loads((package / 'Binaries/Win64' / (info[0] + '.modules')).read_text(encoding='utf-8-sig'))
    if manifest.get('BuildId') != info[1]:
        raise ValueError('编译结果 BuildId 与当前引擎不一致。')
    matches = [p for p in scan_project_plugins(uproject, engine)['plugins']
               if p['id'].casefold() == plan['id'].casefold()]
    if len(matches) > 1:
        raise ValueError('当前工程存在多个同名插件，请先处理重复项。')
    target = Path(matches[0]['path']) if matches else uproject.parent.resolve() / 'Plugins' / plan['id']
    if matches and Path(record['source']).resolve() != target.resolve():
        raise ValueError('工程中的同名插件不是本次编译的来源，不能直接替换。')
    return plan, target


def cleanup_project_build_install(project_path, token):
    stage = project_staging_path(project_path, token)
    if not stage.exists():
        return
    uproject = Path(project_path).expanduser().resolve()
    plugins = (uproject.parent.resolve() / 'Plugins').resolve()
    previous = stage / 'previous'
    if previous.exists():
        record = json.loads((stage / 'deployment.json').read_text(encoding='utf-8'))
        target = Path(record['target']).resolve()
        if target.resolve() == plugins or not target.resolve().is_relative_to(plugins):
            raise ValueError('更新恢复路径超出工程插件目录，已保留暂存目录。')
        cursor = target
        while cursor != plugins:
            if is_link(cursor):
                raise ValueError('更新恢复路径包含链接，已保留暂存目录。')
            cursor = cursor.parent
        if not target.exists():
            previous.rename(target)
    if stage.resolve().parent != plugins:
        raise ValueError('更新暂存目录无效。')
    shutil.rmtree(stage)


def install_project_build(project_path, engine_path, package_path, build_root, token):
    plan, target = inspect_project_build(project_path, engine_path, package_path, build_root)
    uproject = Path(project_path).expanduser().resolve()
    plugins = (uproject.parent.resolve() / 'Plugins').resolve()
    if target.resolve() == plugins or not target.resolve().is_relative_to(plugins):
        raise ValueError('更新目标必须是当前工程 Plugins 内的独立插件。')
    cursor = target
    while cursor != plugins and cursor != cursor.parent:
        if is_link(cursor):
            raise ValueError('更新目标路径包含链接。')
        cursor = cursor.parent
    if not target.exists():
        return install_project_plugin(uproject, package_path, token)
    plugins.mkdir(parents=True, exist_ok=True)
    stage = project_staging_path(uproject, token)
    if stage.exists():
        raise ValueError('更新暂存目录已存在，请重新打开窗口后重试。')
    stage.mkdir(parents=True)
    try:
        copied = stage / 'plugin'
        shutil.copytree(plan['source'], copied)
        validate_plugin(copied)
        if inventory(copied) != inventory(Path(plan['source'])):
            raise ValueError('编译结果复制校验失败，未修改原插件。')
        _, current_target = inspect_project_build(uproject, engine_path, package_path, build_root)
        if current_target != target:
            raise ValueError('目标插件位置已变化，请刷新后重试。')
        (stage / 'deployment.json').write_text(json.dumps({'target': str(target)}), encoding='utf-8')
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.rename(stage / 'previous')
        try:
            copied.rename(target)
        except OSError:
            if (stage / 'previous').exists() and not target.exists():
                (stage / 'previous').rename(target)
            raise
    finally:
        cleanup_project_build_install(uproject, token)
    return {'id': plan['id'], 'path': str(target)}
