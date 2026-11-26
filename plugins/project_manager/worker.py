"""隔离文件访问；由 GUI 负责超时及关闭清理。"""

import json
import sys
from discovery import inspect_project, scan_projects


if __name__ == "__main__":
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if request["operation"] == "inspect":
            result = inspect_project(request["path"])
        else:
            result = scan_projects(request["manual"])
        print(json.dumps(result, ensure_ascii=True))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True))
        sys.exit(1)
