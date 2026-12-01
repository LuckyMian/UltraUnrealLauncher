"""工具链选择、真实版本与目录差异，以及取消后的配置恢复。"""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from plugins.engine_manager.compiler import build_plugin
from plugins.engine_manager.toolchains import discover_toolchains, select_toolchain
from plugins.engine_manager.toolchain_config import NAMESPACE, pinned_toolchain, restore
from test_plugin_compile import cpp_plugin


def toolchain(version, family=None):
    return {'compiler': 'VisualStudio2022', 'version': version, 'family': family or version,
            'path': 'test-msvc'}


class ToolchainTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows 配置锁')
    def test_427_passes_legacy_switch_and_pins_all_uat_child_processes(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = cpp_plugin(root / 'Probe')
            engine = root / 'engine'
            (engine / 'Engine/Build').mkdir(parents=True)
            (engine / 'Engine/Build/Build.version').write_text(
                '{"MajorVersion":4,"MinorVersion":27,"PatchVersion":2}')
            target, state = root / 'BuildConfiguration.xml', root / 'state'
            selected = {**toolchain('14.29.30159'), 'policy': {'source': 'test'}}
            # 子进程模拟 UAT，确认它看到固定的 CompilerVersion 和去除 -2017 的开关。
            code = ('from pathlib import Path; import sys; '
                    'assert "-VS2019" in sys.argv; '
                    'xml=Path(sys.argv[1]).read_text(); '
                    'assert "14.29.30159" in xml and "VisualStudio2022" in xml; '
                    'package=Path(next(x.split("=",1)[1] for x in sys.argv if x.startswith("-Package="))); '
                    'out=package/"Binaries/Win64"; out.mkdir(parents=True); '
                    '(out/"UE4Editor-Probe.dll").touch(); (out/"UE4Editor.modules").touch()')
            with patch('plugins.engine_manager.compiler.automation_command', return_value=[sys.executable, '-c', code, str(target)]), \
                    patch('plugins.engine_manager.compiler.select_toolchain', return_value=selected), \
                    patch('plugins.engine_manager.compiler.recover_config'), \
                    patch('plugins.engine_manager.compiler.pinned_toolchain',
                          side_effect=lambda item, version: pinned_toolchain(item, version, (target, state))):
                package = build_plugin(engine, source, root / 'output', lambda *a, **kw: None)
            self.assertTrue(Path(package, 'Binaries/Win64/UE4Editor-Probe.dll').exists())
            self.assertFalse(target.exists())

    def test_427_rejects_modern_compiler_before_copy_or_launch(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = cpp_plugin(root / 'Probe')
            engine = root / 'engine'
            (engine / 'Engine/Build').mkdir(parents=True)
            (engine / 'Engine/Build/Build.version').write_text(
                '{"MajorVersion":4,"MinorVersion":27,"PatchVersion":2}')
            with patch('plugins.engine_manager.toolchains.discover_toolchains',
                       return_value=[toolchain('14.44.35228')]), \
                    patch('plugins.engine_manager.compiler.recover_config'), \
                    patch('plugins.engine_manager.compiler.automation_command') as command:
                with self.assertRaisesRegex(ValueError, 'v142'):
                    build_plugin(engine, source, root / 'output')
                command.assert_not_called()
            self.assertFalse((root / 'output').exists())
            selected = select_toolchain(engine, '4.27.2', [toolchain('14.29.30159'), toolchain('14.44.35228')])
            self.assertEqual(selected['version'], '14.29.30159')
            self.assertEqual(selected['compiler'], 'VisualStudio2022')

    def test_version_policies_and_unknown_engine(self):
        with TemporaryDirectory() as temp:
            installed = [toolchain(version) for version in ('14.29.30159', '14.33.31631', '14.34.31948', '14.38.33145', '14.44.35228')]
            expected = {'5.0.3': '14.29.30159', '5.1.1': '14.29.30159', '5.2.1': '14.34.31948',
                        '5.3.2': '14.34.31948', '5.4.4': '14.38.33145', '5.5.4': '14.38.33145',
                        '5.6.1': '14.38.33145', '5.7.4': '14.44.35228'}
            for version, wanted in expected.items():
                with self.subTest(version=version):
                    self.assertEqual(select_toolchain(temp, version, installed)['version'], wanted)
            with self.assertRaisesRegex(ValueError, '尚无已核实'):
                select_toolchain(temp, '6.0.0', installed)

    def test_jsonc_policy_uses_executable_for_bans_not_folder(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / 'Engine/Config/Windows/Windows_SDK.json'
            config.parent.mkdir(parents=True)
            config.write_text('''{
                "//note": "this is a valid JSON key",
                "PreferredVisualCppVersions": ["14.44.35207-14.44.99999"], // comment
                "MinimumVisualCppVersion": "14.38.33130",
                "BannedVisualCppVersions": ["14.44.0-14.44.35210"],
            }''')
            fixed = toolchain('14.44.35228', '14.44.35207')
            selected = select_toolchain(root, '5.7.4', [fixed, toolchain('14.38.33145')])
            self.assertEqual(selected['version'], '14.44.35228')
            self.assertEqual(selected['policy']['source'], str(config))
            selected = select_toolchain(root, '5.7.4', [toolchain('14.44.35207'), toolchain('14.38.33145')])
            self.assertEqual(selected['version'], '14.38.33145')
            with self.assertRaisesRegex(ValueError, '缺少'):
                select_toolchain(root, '5.7.4', [toolchain('14.44.35207')])

    def test_discovery_requires_complete_x64_toolset(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / '2022/Community/VC/Tools/MSVC'
            folder = root / '14.44.35207'
            for name in ('bin/Hostx64/x64/cl.exe', 'bin/Hostx64/x64/link.exe',
                         'include/vcruntime.h', 'lib/x64/libcmt.lib'):
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            (root / '14.38.33130').mkdir()
            with patch('plugins.engine_manager.toolchains.file_version', return_value='14.44.35228'):
                found = discover_toolchains([root])
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]['version'], '14.44.35228')
            self.assertEqual(found[0]['compiler'], 'VisualStudio2022')

    def test_discovery_supports_vs2026_directory_18(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / '18/Community/VC/Tools/MSVC'
            folder = root / '14.52.37025'
            for name in ('bin/Hostx64/x64/cl.exe', 'bin/Hostx64/x64/link.exe',
                         'include/vcruntime.h', 'lib/x64/libcmt.lib'):
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            with patch('plugins.engine_manager.toolchains.file_version', return_value='14.52.37029'):
                found = discover_toolchains([root])
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]['version'], '14.52.37029')
            self.assertEqual(found[0]['family'], '14.52.37025')
            self.assertEqual(found[0]['compiler'], 'VisualStudio2026')

    @unittest.skipUnless(os.name == 'nt', 'Windows 配置锁')
    def test_config_restores_exact_bytes_after_failure_and_locks_concurrent_builds(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            target, state = root / 'BuildConfiguration.xml', root / 'state'
            original = (f'<?xml version="1.0"?><Configuration xmlns="{NAMESPACE}">\r\n'
                        '<!-- keep --><BuildConfiguration><bUseUnityBuild>false</bUseUnityBuild>'
                        '</BuildConfiguration></Configuration>').encode()
            target.write_bytes(original)
            with self.assertRaisesRegex(RuntimeError, 'probe'):
                with pinned_toolchain(toolchain('14.38.33145'), '5.4.4', (target, state)):
                    xml = ET.fromstring(target.read_bytes())
                    self.assertEqual(xml.find(f'{{{NAMESPACE}}}WindowsPlatform/{{{NAMESPACE}}}CompilerVersion').text,
                                     '14.38.33145')
                    with self.assertRaisesRegex(RuntimeError, '已有插件编译'):
                        with pinned_toolchain(toolchain('14.44.35228'), '5.7.4', (target, state)):
                            pass
                    raise RuntimeError('probe')
            self.assertEqual(target.read_bytes(), original)
            self.assertFalse((state / 'restore.json').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows 配置锁')
    def test_killed_worker_config_can_be_recovered(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            target, state = root / 'BuildConfiguration.xml', root / 'state'
            code = ('from pathlib import Path; from plugins.engine_manager.toolchain_config import pinned_toolchain; '
                    'import sys,time; '
                    'ctx=pinned_toolchain({"compiler":"VisualStudio2022","version":"14.29.30159"}, "4.27.2", '
                    '(Path(sys.argv[1]),Path(sys.argv[2]))); ctx.__enter__(); print("ready",flush=True); time.sleep(120)')
            with subprocess.Popen([sys.executable, '-c', code, str(target), str(state)], stdout=subprocess.PIPE) as process:
                try:
                    self.assertEqual(process.stdout.readline().strip(), b'ready')
                    process.kill()
                    process.wait(timeout=5)
                    self.assertTrue(target.exists())
                    restore(state)
                    self.assertFalse(target.exists())
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)

    @unittest.skipUnless(os.name == 'nt', 'Windows 配置锁')
    def test_external_changes_are_not_overwritten(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            target, state = root / 'BuildConfiguration.xml', root / 'state'
            with self.assertRaisesRegex(RuntimeError, '其它程序修改'):
                with pinned_toolchain(toolchain('14.38.33145'), '5.4.4', (target, state)):
                    target.write_bytes(b'external change')
            self.assertEqual(target.read_bytes(), b'external change')
            self.assertTrue((state / 'restore.json').exists())
