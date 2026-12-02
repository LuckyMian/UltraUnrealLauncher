"""校验并规范插件安装目录，暂存复制成功后才发布到 Marketplace。"""

import os
from pathlib import Path
import re
import shutil
from uuid import uuid4

try:
    from .installed_plugins import read_descriptor, scan_installed_plugins, scan_project_plugins
except ImportError:  # 后台 worker 以脚本启动。
    from installed_plugins import read_descriptor, scan_installed_plugins, scan_project_plugins


def is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def find_plugin(selected: Path) -> tuple[Path, list[str]]:
    if not selected.is_dir():
        raise ValueError("所选文件夹不存在或不是目录。")
    if is_link(selected):
        raise ValueError("请选择实际插件目录，不支持符号链接或目录联接。")
    selected = selected.resolve()
    repairs = []
    root = selected
    # 误选插件内部目录时，向上寻找实际插件根目录。
    for _ in range(5):
        descriptors = list(root.glob("*.uplugin"))
        if descriptors:
            if len(descriptors) != 1:
                raise ValueError("目录含多个 .uplugin，无法确定要安装的插件，请分别选择。")
            if root != selected:
                repairs.append(f"已从子目录定位插件根目录：{root}")
            return descriptors[0], repairs
        if root.name.casefold() not in {"content", "source", "binaries", "win64", "resources", "config", "private", "public"}:
            break
        root = root.parent
    # 自动解开下载包/项目中的包装层，遇到插件后不再进入插件内部。
    pending = [(selected, 0)]
    candidates = []
    count = 0
    while pending:
        folder, depth = pending.pop()
        count += 1
        if count > 3000:
            raise ValueError("所选目录过大，请选择更接近插件根目录的文件夹。")
        if is_link(folder):
            raise ValueError(f"目录包含链接，无法安全修正：{folder}")
        entries = list(folder.iterdir())
        matches = [p for p in entries if p.suffix.casefold() == ".uplugin" and p.is_file()]
        if matches:
            candidates.extend(matches)
            if len(candidates) > 1:
                raise ValueError("所选文件夹包含多个插件，请选择其中一个插件目录。")
        elif depth < 6:
            pending.extend((p, depth + 1) for p in entries if p.is_dir() and
                           p.name.casefold() not in {".git", "binaries", "intermediate", "content", "source", "saved"})
    if not candidates:
        raise ValueError("未找到 .uplugin 描述文件，无法修正。请选择插件根目录或包含单个插件的包装目录。")
    descriptor = candidates[0]
    if descriptor.parent != selected:
        repairs.append(f"已去除外层包装，定位插件根目录：{descriptor.parent}")
    return descriptor, repairs


def validate_plugin(selected: str | Path) -> dict:
    descriptor, repairs = find_plugin(Path(selected).expanduser())
    plugin_root = descriptor.parent
    plugin_id = descriptor.stem
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", plugin_id) or plugin_id.upper() in {
            "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        raise ValueError("插件描述文件名称无效，需使用合法的英文插件标识。")
    try:
        data = read_descriptor(descriptor)
    except (OSError, ValueError) as exc:
        raise ValueError(f".uplugin 描述文件无法读取或格式错误：{exc}") from exc
    if type(data.get("FileVersion")) is not int or not 1 <= data["FileVersion"] <= 3:
        raise ValueError(".uplugin 缺少有效的 FileVersion（应为 1、2 或 3），无法自动修正。")
    modules = data.get("Modules", [])
    if not isinstance(modules, list):
        raise ValueError(".uplugin 的 Modules 必须是数组，无法自动修正。")
    notes = []
    for module in modules:
        if not isinstance(module, dict) or not isinstance(module.get("Name"), str) or not re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_]*", module["Name"]) or not isinstance(module.get("Type"), str) or not module["Type"]:
            raise ValueError("模块缺少有效的 Name/Type，无法自动修正。")
        name = module["Name"]
        source = plugin_root / "Source" / name / f"{name}.Build.cs"
        binaries = plugin_root / "Binaries/Win64"
        binary = binaries.is_dir() and any(p.is_file() and p.suffix.casefold() == ".dll" and
                 p.stem.casefold().endswith("-" + name.casefold()) for p in binaries.iterdir())
        if not source.is_file() and not binary:
            raise ValueError(f"模块 {name} 缺少 Source/{name}/{name}.Build.cs 或对应 Win64 DLL，无法自动补齐。")
        if source.is_file() and not binary:
            notes.append(f"模块 {name} 为源码模块，使用时可能需要编译。")
    if not modules and not (data.get("CanContainContent") is True and (plugin_root / "Content").is_dir()):
        raise ValueError("插件既无有效模块，也无 CanContainContent=true 的 Content 目录，无法修正缺失内容。")
    # 不复制指向源目录外的内容，也不让目录联接造成循环。
    def walk_error(error):
        raise error
    for current, directories, files in os.walk(plugin_root, followlinks=False, onerror=walk_error):
        for name in directories + files:
            path = Path(current) / name
            if is_link(path):
                raise ValueError(f"插件内包含符号链接或目录联接，请先还原为实际文件：{path}")
        if Path(current) != plugin_root and any(name.casefold().endswith(".uplugin") for name in files):
            raise ValueError("插件内部还包含另一个 .uplugin，无法确定结构，请拆分后分别添加。")
    if plugin_root.name != plugin_id:
        repairs.append(f"安装目录将按插件标识规范为 {plugin_id}（原目录不变）。")
    return {"source": str(plugin_root), "id": plugin_id, "repairs": repairs, "notes": notes}


def staging_path(engine_path: str | Path, token: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("安装任务标识无效")
    marketplace = (Path(engine_path).resolve() / "Engine/Plugins/Marketplace").resolve()
    stage = marketplace / (".uul-install-" + token)
    if stage.resolve().parent != marketplace or is_link(stage):
        raise ValueError("安装暂存目录超出目标 Marketplace")
    return stage


def cleanup_staging(engine_path: str | Path, token: str):
    stage = staging_path(engine_path, token)
    if stage.exists():
        shutil.rmtree(stage)


def install_plugin(engine_path: str | Path, selected: str | Path, token: str | None = None) -> dict:
    root = Path(engine_path).resolve()
    binaries = root / "Engine/Binaries/Win64"
    if not any((binaries / name).is_file() for name in ("UnrealEditor.exe", "UE4Editor.exe")):
        raise ValueError("目标引擎无效或已被移除。")
    plan = validate_plugin(selected)
    plugin_id = plan["id"]
    plugins_root = root / "Engine/Plugins"
    # 同名插件即使安装在其他分类，也不能再复制一份。
    def walk_error(error):
        raise error
    if plugins_root.is_dir():
        for current, directories, files in os.walk(plugins_root, onerror=walk_error):
            directories[:] = [name for name in directories if name.casefold() not in
                              {"content", "source", "binaries", "intermediate", "saved", "resources"}
                              and not name.startswith(".uul-install-")]
            if any(Path(name).stem.casefold() == plugin_id.casefold() and
                   name.casefold().endswith(".uplugin") for name in files):
                raise ValueError(f"引擎已安装同名插件 {plugin_id}：{current}。请先处理已有版本。")
    marketplace = plugins_root / "Marketplace"
    marketplace.mkdir(parents=True, exist_ok=True)
    destination = marketplace / plugin_id
    if destination.exists() or is_link(destination):
        raise ValueError(f"目标目录已存在，未覆盖：{destination}")
    stage_token = token or uuid4().hex
    stage = staging_path(root, stage_token)
    if stage.exists():
        raise ValueError("安装暂存目录已存在，请重试。")
    try:
        shutil.copytree(plan["source"], stage)
        # 暂存副本再校验，完整复制后才使其出现在正式安装目录。
        validate_plugin(stage)
        if destination.exists() or is_link(destination):
            raise ValueError(f"目标目录已存在，未覆盖：{destination}")
        stage.rename(destination)
    finally:
        cleanup_staging(root, stage_token)
    return {**plan, "path": str(destination)}


def remove_plugin(engine_path: str | Path, plugin_path: str | Path, plugin_id: str) -> dict:
    root = Path(engine_path).resolve()
    plugins_root = root / "Engine/Plugins"
    selected = Path(plugin_path).absolute()
    target = selected.resolve()
    # 递归删除前验证最终绝对路径，只允许引擎插件目录内的独立插件。
    if target == plugins_root.resolve() or not target.is_relative_to(plugins_root.resolve()):
        raise ValueError("移除目标必须是当前引擎 Plugins 内的独立插件目录。")
    cursor = selected
    while cursor != root and cursor != cursor.parent:
        if is_link(cursor):
            raise ValueError("插件路径包含符号链接或目录联接，不能直接移除。")
        cursor = cursor.parent
    if not target.is_dir():
        raise ValueError("插件目录已不存在，请刷新列表。")
    descriptors = list(target.glob("*.uplugin"))
    if len(descriptors) != 1 or descriptors[0].stem != plugin_id:
        raise ValueError("插件描述文件与所选记录不一致，请刷新后重试。")
    result = scan_installed_plugins(root)
    if not any(row["id"] == plugin_id and Path(row["path"]).resolve() == target for row in result["plugins"]):
        raise ValueError("该插件属于引擎自带项或无法确认是额外插件，拒绝移除。")
    def walk_error(error):
        raise error
    for current, directories, files in os.walk(target, followlinks=False, onerror=walk_error):
        for name in directories + files:
            if is_link(Path(current) / name):
                raise ValueError("插件内部包含链接，无法安全移除。")
        if Path(current) != target and any(name.casefold().endswith(".uplugin") for name in files):
            raise ValueError("目标目录内还包含其他插件，拒绝整体移除。")
    # 再次检查解析路径，避免删除插件目录以外的目标。
    if selected.resolve() != target or not target.is_relative_to(plugins_root.resolve()):
        raise ValueError("插件路径已发生变化，请刷新后重试。")
    try:
        shutil.rmtree(target)
    except OSError as exc:
        raise OSError(f"移除失败，可能已删除部分文件。请关闭占用程序并检查目录 {target}：{exc}") from exc
    return {"id": plugin_id, "path": str(target)}


def _project_plugins_root(project_path: str | Path) -> Path:
    target = Path(project_path).expanduser().resolve()
    if target.is_dir():
        matches = sorted(target.glob("*.uproject"), key=lambda p: p.name.casefold())
        if len(matches) != 1:
            raise ValueError(f"目录内未找到唯一的 .uproject 文件：{target}")
        target = matches[0]
    if not target.is_file() or target.suffix.casefold() != ".uproject":
        raise ValueError("目标工程无效或已被移除。")
    plugins_root = target.parent.resolve() / "Plugins"
    if plugins_root.exists() and (is_link(plugins_root) or not plugins_root.is_dir()):
        raise ValueError(f"工程 Plugins 路径无效或为链接：{plugins_root}")
    return plugins_root


def project_staging_path(project_path: str | Path, token: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("安装任务标识无效")
    plugins_root = _project_plugins_root(project_path).resolve()
    stage = plugins_root / (".uul-install-" + token)
    if stage.resolve().parent != plugins_root or is_link(stage):
        raise ValueError("安装暂存目录超出工程 Plugins 目录")
    return stage


def cleanup_project_staging(project_path: str | Path, token: str):
    stage = project_staging_path(project_path, token)
    if stage.exists():
        shutil.rmtree(stage)


def install_project_plugin(project_path: str | Path, selected: str | Path, token: str | None = None) -> dict:
    plugins_root = _project_plugins_root(project_path)
    plan = validate_plugin(selected)
    plugin_id = plan["id"]
    def walk_error(error):
        raise error
    if plugins_root.is_dir():
        for current, directories, files in os.walk(plugins_root, followlinks=False, onerror=walk_error):
            directories[:] = [
                name for name in directories
                if name.casefold() not in {"content", "source", "binaries", "intermediate", "saved", "resources", ".git", ".svn"}
                and not name.startswith(".uul-install-")
                and not is_link(Path(current) / name)
            ]
            if any(Path(name).stem.casefold() == plugin_id.casefold() and
                   name.casefold().endswith(".uplugin") for name in files):
                raise ValueError(f"工程已安装同名插件 {plugin_id}：{current}。请先处理已有版本。")
    plugins_root.mkdir(parents=True, exist_ok=True)
    destination = plugins_root / plugin_id
    if destination.exists() or is_link(destination):
        raise ValueError(f"目标目录已存在，未覆盖：{destination}")
    stage_token = token or uuid4().hex
    stage = project_staging_path(project_path, stage_token)
    if stage.exists():
        raise ValueError("安装暂存目录已存在，请重试。")
    try:
        shutil.copytree(plan["source"], stage)
        validate_plugin(stage)
        if destination.exists() or is_link(destination):
            raise ValueError(f"目标目录已存在，未覆盖：{destination}")
        stage.rename(destination)
    finally:
        cleanup_project_staging(project_path, stage_token)
    return {**plan, "path": str(destination)}


def remove_project_plugin(project_path: str | Path, plugin_path: str | Path, plugin_id: str) -> dict:
    plugins_root = _project_plugins_root(project_path).resolve()
    project_root = plugins_root.parent
    selected = Path(plugin_path).absolute()
    target = selected.resolve()
    if target == plugins_root or not target.is_relative_to(plugins_root):
        raise ValueError("移除目标必须是当前工程 Plugins 内的独立插件目录。")
    cursor = selected
    while cursor != project_root and cursor != cursor.parent:
        if is_link(cursor):
            raise ValueError("插件路径包含符号链接或目录联接，不能直接移除。")
        cursor = cursor.parent
    if not target.is_dir():
        raise ValueError("插件目录已不存在，请刷新列表。")
    descriptors = list(target.glob("*.uplugin"))
    if len(descriptors) != 1 or descriptors[0].stem != plugin_id:
        raise ValueError("插件描述文件与所选记录不一致，请刷新后重试。")
    result = scan_project_plugins(project_path)
    if not any(row["id"] == plugin_id and Path(row["path"]).resolve() == target for row in result["plugins"]):
        raise ValueError("无法确认所选插件属于当前工程，请刷新后重试。")
    def walk_error(error):
        raise error
    for current, directories, files in os.walk(target, followlinks=False, onerror=walk_error):
        for name in directories + files:
            if is_link(Path(current) / name):
                raise ValueError("插件内部包含链接，无法安全移除。")
        if Path(current) != target and any(name.casefold().endswith(".uplugin") for name in files):
            raise ValueError("目标目录内还包含其他插件，拒绝整体移除。")
    if selected.resolve() != target or not target.is_relative_to(plugins_root):
        raise ValueError("插件路径已发生变化，请刷新后重试。")
    try:
        shutil.rmtree(target)
    except OSError as exc:
        raise OSError(f"移除失败，可能已删除部分文件。请关闭占用程序并检查目录 {target}：{exc}") from exc
    return {"id": plugin_id, "path": str(target)}
