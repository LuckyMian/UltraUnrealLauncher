"""工程编译后台入口，Job 保证取消时终止整棵构建进程树。"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from plugins.engine_manager.compiler import protect_process_tree
from plugins.project_manager.build import build_project

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    try:
        job = protect_process_tree()
        build_project(*sys.argv[1:5])
    except Exception as exc:
        print(f"编译失败：{exc}", flush=True)
        sys.exit(1)
