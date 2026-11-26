"""工程插件检查和二进制清理的后台入口。"""

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from plugins.project_manager.project_plugins import scan_project_plugins, cleanup_plan, clean_binaries

if __name__ == "__main__":
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if request["operation"] == "scan":
            result = scan_project_plugins(request["project"], request["engine"])
        elif request["operation"] == "plan":
            result = cleanup_plan(request["project"])
        elif request["operation"] == "clean":
            result = clean_binaries(request["project"], request["approved"])
        else:
            raise ValueError("未知工程维护操作")
        print(json.dumps(result, ensure_ascii=True))
    except Exception as exc:
        print(json.dumps(dict(error=str(exc)), ensure_ascii=True))
        sys.exit(1)
