"""在可终止的独立进程中执行磁盘探测，避免界面阻塞。"""

import json
import sys
from discovery import inspect_engine, path_key, scan_engines
from installed_plugins import scan_installed_plugins
from installer import install_plugin, remove_plugin
from backups import backup_plugin, scan_backups, restore_backup
from build_install import install_build


if __name__ == "__main__":
    try:
        if sys.argv[1] == "install-build":
            result = install_build(*sys.argv[2:6])
        elif sys.argv[1] == "backup":
            result = backup_plugin(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6])
        elif sys.argv[1] == "backups":
            result = scan_backups(sys.argv[2], sys.argv[3])
        elif sys.argv[1] == "restore":
            result = restore_backup(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
        elif sys.argv[1] == "remove":
            result = remove_plugin(sys.argv[2], sys.argv[3], sys.argv[4])
        elif sys.argv[1] == "install":
            result = install_plugin(sys.argv[2], sys.argv[3], sys.argv[4])
        elif sys.argv[1] == "plugins":
            result = scan_installed_plugins(sys.argv[2])
        elif sys.argv[1] == "inspect":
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
