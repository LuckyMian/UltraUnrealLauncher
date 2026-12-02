"""启动入口；业务功能由 plugins 目录中的插件提供。"""

import argparse
from logging.handlers import RotatingFileHandler
import logging
from pathlib import Path
import sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from launcher.input_guards import install_spinbox_wheel_guard
from launcher.window import LauncherWindow


def main() -> int:
    parser = argparse.ArgumentParser(description="Ultra Unreal Launcher")
    parser.add_argument("--smoke-test", action="store_true", help="验证插件加载和导航后退出")
    args = parser.parse_args()
    project_root = Path(__file__).resolve().parent
    log_directory = project_root / "logs"
    log_directory.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[RotatingFileHandler(
            log_directory / "launcher.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )],
    )
    app = QApplication([sys.argv[0]])
    app.setApplicationName("Ultra Unreal Launcher")
    app.setOrganizationName("UltraUnrealLauncher")
    install_spinbox_wheel_guard(app)
    window = LauncherWindow(project_root, persist_layout=not args.smoke_test)
    window.show_with_saved_state()
    if args.smoke_test:
        def verify() -> None:
            passed = window.isVisible() and bool(window.manager.loaded) and not window.manager.errors
            passed = passed and window.pages.currentWidget() is window.home
            for row, plugin in enumerate(window.manager.loaded):
                window.menu.setCurrentRow(row)
                passed = passed and window.pages.currentWidget() is plugin.widget
            window.home_button.click()
            passed = passed and window.pages.currentWidget() is window.home and window.menu.currentRow() == -1
            print("GUI smoke test: " + ("PASS" if passed else "FAIL"), flush=True)
            window.close()
            app.exit(0 if passed else 1)

        QTimer.singleShot(600, verify)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
