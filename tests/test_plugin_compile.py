"""独立编译的输入拒绝、输出隔离、失败记录与窗口生命周期。"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from plugins.engine_manager.compiler import automation_command, build_plugin, validate_source
from plugins.engine_manager.plugin_dialog import EnginePluginsDialog

app = QApplication.instance() or QApplication([])


def cpp_plugin(root):
    root.mkdir(parents=True)
    (root / 'Probe.uplugin').write_text(json.dumps({'FileVersion': 3, 'Version': 1,
        'VersionName': '1.0', 'FriendlyName': 'UUL Compile Probe', 'Modules': [
            {'Name': 'Probe', 'Type': 'Runtime', 'LoadingPhase': 'Default'}]}), encoding='utf-8')
    module = root / 'Source/Probe'
    module.mkdir(parents=True)
    (module / 'Probe.Build.cs').write_text('using UnrealBuildTool; public class Probe : ModuleRules { public Probe(ReadOnlyTargetRules Target) : base(Target) { PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs; PublicDependencyModuleNames.Add("Core"); } }', encoding='utf-8')
    (module / 'Probe.cpp').write_text('#include "Modules/ModuleManager.h"\nIMPLEMENT_MODULE(FDefaultModuleImpl, Probe)\n', encoding='utf-8')
    return root


class CompileTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows Job 进程树测试')
    def test_killing_worker_terminates_child_process(self):
        import ctypes
        from ctypes import wintypes
        import subprocess
        import sys
        code = ('from plugins.engine_manager.compiler import protect_process_tree; '
                'import subprocess, sys, time; job = protect_process_tree(); '
                'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"]); '
                'print(child.pid, flush=True); time.sleep(120)')
        process = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, text=True)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = None
        try:
            child_pid = int(process.stdout.readline())
            handle = kernel.OpenProcess(0x100000, False, child_pid)
            self.assertTrue(handle)
            process.kill()
            process.wait(timeout=5)
            self.assertEqual(kernel.WaitForSingleObject(handle, 5000), 0)
        finally:
            if handle:
                kernel.CloseHandle(handle)
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            process.stdout.close()

    def test_rejects_content_and_binary_only(self):
        with TemporaryDirectory() as temp:
            root = cpp_plugin(Path(temp) / 'Probe')
            self.assertEqual(validate_source(root)['id'], 'Probe')
            (root / 'Source/Probe/Probe.cpp').unlink()
            with self.assertRaisesRegex(ValueError, '实现源码'):
                validate_source(root)
            (root / 'Probe.uplugin').write_text('{"FileVersion":3,"CanContainContent":true}')
            (root / 'Content').mkdir()
            with self.assertRaisesRegex(ValueError, '内容插件'):
                validate_source(root)

    def test_output_protection_and_failure_metadata(self):
        with TemporaryDirectory() as temp:
            base = Path(temp)
            source = cpp_plugin(base / 'source folder/Probe')
            engine = base / 'engine folder'
            (engine / 'Engine/Build').mkdir(parents=True)
            (engine / 'Engine/Build/Build.version').write_text('{"MajorVersion":5,"MinorVersion":7,"PatchVersion":4}')
            # 真正的子进程失败，验证参数含空格和独立源码副本。
            import sys
            toolchain = {'compiler': 'VisualStudio2022', 'version': '14.44.35228', 'family': '14.44.35207',
                         'path': 'test-msvc', 'policy': {'source': 'test'}}
            with patch('plugins.engine_manager.compiler.automation_command', return_value=[sys.executable, '-c', 'import sys; print("probe failure"); sys.exit(7)']), \
                    patch('plugins.engine_manager.compiler.select_toolchain', return_value=toolchain), \
                    patch('plugins.engine_manager.compiler.recover_config'), \
                    patch('plugins.engine_manager.compiler.pinned_toolchain', return_value=nullcontext()):
                with self.assertRaisesRegex(ValueError, '不能位于'):
                    build_plugin(engine, source, source / 'output')
                with self.assertRaisesRegex(RuntimeError, '退出码 7'):
                    build_plugin(engine, source, base / 'output', lambda *a, **kw: None)
            record = next((base / 'output').glob('*/*/build.json'))
            data = json.loads(record.read_text(encoding='utf-8'))
            self.assertEqual(data['status'], 'failed')
            self.assertEqual(data['engine_version'], '5.7.4')
            self.assertEqual(data['toolchain']['version'], '14.44.35228')
            self.assertIn('probe failure', record.with_name('build.log').read_text(encoding='utf-8'))
            self.assertTrue((record.parent / 'Source/Probe/Probe.uplugin').exists())
            self.assertFalse((source / 'Config').exists())

    def test_build_dialog_release_and_retry(self):
        with TemporaryDirectory() as temp:
            dialog = EnginePluginsDialog(temp, '5.7.4', project_root=temp)
            dialog.show()
            deadline = time.monotonic() + 10
            while not dialog.refresh_button.isEnabled() and time.monotonic() < deadline:
                QTest.qWait(25)
            dialog.open_build()
            child = dialog.build_dialog
            self.assertIsNotNone(child)
            child.source.setText(str(Path(temp) / 'missing'))
            child.start()
            deadline = time.monotonic() + 10
            while not child.start_button.isEnabled() and time.monotonic() < deadline:
                QTest.qWait(25)
            self.assertIn('编译失败', child.state.text())
            self.assertIn('不存在', child.log.toPlainText())
            child.close()
            self.assertIsNone(dialog.build_dialog)
            dialog.open_build()
            dialog.close()
            self.assertIsNone(dialog.build_dialog)

    def test_automation_entry_points(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / 'Engine/Binaries/DotNET'
            folder.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'AutomationTool'):
                automation_command(root)
            (folder / 'AutomationTool.exe').touch()
            self.assertEqual(automation_command(root), [str((folder / 'AutomationTool.exe').resolve())])
