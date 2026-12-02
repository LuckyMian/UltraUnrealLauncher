"""在可终止的独立进程中执行磁盘探测，避免界面阻塞。"""

import json
import sys
from discovery import inspect_engine, path_key, scan_engines
from installed_plugins import scan_installed_plugins, scan_project_plugins
from installer import install_plugin, install_project_plugin, remove_plugin, remove_project_plugin
from backups import (
    backup_plugin, backup_project_plugin, restore_backup, restore_project_backup, scan_backups, scan_project_backups,
)
from build_install import install_build, install_project_build


if __name__ == "__main__":
    try:
        cmd = sys.argv[1]
        if cmd == "install-build":
            result = install_build(*sys.argv[2:6])
        elif cmd == "project-install-build":
            result = install_project_build(*sys.argv[2:7])
        elif cmd == "backup":
            result = backup_plugin(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6])
        elif cmd == "project-backup":
            result = backup_project_plugin(
                sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6],
                sys.argv[7] if len(sys.argv) > 7 else "",
            )
        elif cmd == "backups":
            result = scan_backups(sys.argv[2], sys.argv[3])
        elif cmd == "project-backups":
            result = scan_project_backups(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "")
        elif cmd == "restore":
            result = restore_backup(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
        elif cmd == "project-restore":
            result = restore_project_backup(
                sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5],
                sys.argv[6] if len(sys.argv) > 6 else "",
            )
        elif cmd == "remove":
            result = remove_plugin(sys.argv[2], sys.argv[3], sys.argv[4])
        elif cmd == "project-remove":
            result = remove_project_plugin(sys.argv[2], sys.argv[3], sys.argv[4])
        elif cmd == "install":
            result = install_plugin(sys.argv[2], sys.argv[3], sys.argv[4])
        elif cmd == "project-install":
            result = install_project_plugin(sys.argv[2], sys.argv[3], sys.argv[4])
        elif cmd == "plugins":
            result = scan_installed_plugins(sys.argv[2])
        elif cmd == "project-plugins":
            result = scan_project_plugins(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
        elif cmd == "inspect":
            result = inspect_engine(sys.argv[2])
        else:
            result = scan_engines()
            found = {path_key(row["path"]): row for row in result["engines"]}
            for saved in json.loads(sys.argv[3]):
                key = path_key(saved["path"])
                if key in found:
                    continue
                try:
                    row = inspect_engine(saved["path"])
                except (OSError, ValueError) as exc:
                    row = {**saved, "warning": "不可用：" + str(exc)}
                    result["errors"].append(f"{saved['path']}：{exc}")
                found[key] = {**row, "source": "手动添加"}
            result["engines"] = list(found.values())
        print(json.dumps(result, ensure_ascii=True))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True))
        sys.exit(1)
