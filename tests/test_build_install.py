"""编译产物直接安装、替换回滚及列表刷新验证。"""

import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtCore import QProcess
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from plugins.engine_manager.build_install import install_build, cleanup_build_install
from plugins.engine_manager.installed_plugins import scan_installed_plugins
from plugins.engine_manager.installer import staging_path
from plugins.engine_manager.plugin_dialog import EnginePluginsDialog
from test_plugin_compile import cpp_plugin

app = QApplication.instance() or QApplication([])


def fixture(base):
    engine = base / 'engine'
    binaries = engine / 'Engine/Binaries/Win64'
    binaries.mkdir(parents=True)
    (binaries / 'UnrealEditor.exe').touch()
    (binaries / 'UnrealEditor.modules').write_text('{"BuildId":"current"}')
    build = engine / 'Engine/Build'
    build.mkdir()
    (build / 'Build.version').write_text('{"MajorVersion":5,"MinorVersion":1,"PatchVersion":1}')
    target = cpp_plugin(engine / 'Engine/Plugins/Marketplace/Probe')
    (target / 'old.txt').write_text('old plugin')
    project = base / 'launcher'
    builds = project / 'plugin_builds'
    package = builds / '5.1.1' / uuid4().hex / 'Package'
    shutil.copytree(target, package)
    (package / 'old.txt').unlink()
    binary = package / 'Binaries/Win64'
    binary.mkdir(parents=True)
    (binary / 'UnrealEditor-Probe.dll').write_bytes(b'new binary')
    (binary / 'UnrealEditor.modules').write_text(
        '{"BuildId":"current","Modules":{"Probe":"UnrealEditor-Probe.dll"}}')
    (package.parent / 'build.json').write_text(json.dumps({
        'engine': str(engine), 'engine_version': '5.1.1', 'source': str(target),
        'package': str(package), 'status': 'succeeded'}))
    return engine, target, project, package


class BuildInstallTests(unittest.TestCase):
    def wait(self, condition):
        deadline = time.monotonic() + 15
        while not condition() and time.monotonic() < deadline:
            QTest.qWait(25)
        self.assertTrue(condition())

    def test_install_overwrites_without_backup_and_status_becomes_normal(self):
        with TemporaryDirectory() as temp:
            engine, target, project, package = fixture(Path(temp))
            self.assertEqual(scan_installed_plugins(engine)['plugins'][0]['status'], '没有编译')
            install_build(engine, package, project / 'plugin_builds', uuid4().hex)
            self.assertEqual(scan_installed_plugins(engine)['plugins'][0]['status'], '正常')
            self.assertFalse((project / 'plugin_backups').exists())
            self.assertFalse((target / 'old.txt').exists())
            self.assertTrue(package.is_dir())
            self.assertFalse(list(target.parent.glob('.uul-install-*')))

    def test_invalid_build_rejected_without_touching_installed_plugin(self):
        with TemporaryDirectory() as temp:
            engine, target, project, package = fixture(Path(temp))
            (package / 'Binaries/Win64/UnrealEditor.modules').write_text(
                '{"BuildId":"wrong","Modules":{"Probe":"UnrealEditor-Probe.dll"}}')
            with self.assertRaisesRegex(ValueError, '不匹配'):
                install_build(engine, package, project / 'plugin_builds', uuid4().hex)
            self.assertTrue((target / 'old.txt').exists())
            self.assertFalse((project / 'plugin_backups').exists())

    def test_publish_failure_rolls_back_original_plugin(self):
        with TemporaryDirectory() as temp:
            engine, target, project, package = fixture(Path(temp))
            token = uuid4().hex
            copied = staging_path(engine, token) / 'plugin'
            rename = Path.rename

            def fail_publish(path, destination):
                if path == copied:
                    raise OSError('模拟文件占用')
                return rename(path, destination)

            with patch.object(Path, 'rename', fail_publish):
                with self.assertRaisesRegex(OSError, '文件占用'):
                    install_build(engine, package, project / 'plugin_builds', token)
            self.assertTrue((target / 'old.txt').is_file())
            self.assertFalse(staging_path(engine, token).exists())

    def test_interrupted_swap_restores_old_directory(self):
        with TemporaryDirectory() as temp:
            engine, target, project, package = fixture(Path(temp))
            token = uuid4().hex
            stage = staging_path(engine, token)
            stage.mkdir()
            (stage / 'deployment.json').write_text(json.dumps({'target': str(target)}))
            target.rename(stage / 'previous')
            cleanup_build_install(engine, token)
            self.assertTrue((target / 'old.txt').is_file())
            self.assertFalse(stage.exists())

    def test_success_installs_without_prompt_or_backup_and_refreshes_parent(self):
        with TemporaryDirectory() as temp:
            engine, target, project, package = fixture(Path(temp))
            dialog = EnginePluginsDialog(str(engine), '5.1.1', project_root=project)
            self.addCleanup(dialog.close)
            dialog.show()
            self.wait(lambda: dialog.refresh_button.isEnabled())
            dialog.table.selectRow(0)
            dialog.open_build()
            child = dialog.build_dialog
            self.assertTrue(child.install_button.isEnabled())
            child.log.setPlainText('UUL_BUILD_RESULT=' + json.dumps({'package': str(package)}))
            with patch('plugins.engine_manager.build_dialog.QMessageBox.question') as question:
                child.process_finished(0, QProcess.ExitStatus.NormalExit)
                self.wait(lambda: '编译结果已安装' in child.state.text())
                question.assert_not_called()
            self.wait(lambda: dialog.refresh_button.isEnabled())
            self.assertEqual(dialog.table.item(0, 5).text(), '正常', dialog.state.text())
            self.assertFalse((project / 'plugin_backups').exists())
