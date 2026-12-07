from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

from plugins.oss_publisher.packer.config import PackConfig, PackError
from plugins.oss_publisher.packer.guards import check_io_container_integrity, verify_effective_records
from plugins.oss_publisher.packer.manifest import FileRecord, PakEntry, PakManifest
from plugins.oss_publisher.packer.pipeline import PackRequest, run_pack_pipeline
from plugins.oss_publisher.packer.planner import plan_pack
from plugins.oss_publisher.packer.stage_sync import SourceFile


def _src(rel: str, size: int, tag: str = "v1") -> SourceFile:
    sha1 = hashlib.sha1(f"{rel}:{size}:{tag}".encode("utf-8")).hexdigest()
    return SourceFile(rel=rel, src=Path(f"C:/virtual/{rel}"), size=size, sha1=sha1, mtime_ns=1)


def _create_fake_unrealpak(path: Path) -> Path:
    script = """import re
import sys
from pathlib import Path

args = sys.argv[1:]
if args and args[0].startswith('-CreateGlobalContainer='):
    global_utoc = Path(args[0].split('=', 1)[1])
    global_utoc.parent.mkdir(parents=True, exist_ok=True)
    global_utoc.write_bytes(b'GLOBAL_UTOC')
    global_utoc.with_suffix('.ucas').write_bytes(b'GLOBAL_UCAS')
    cmd_arg = next(a for a in args if a.startswith('-Commands='))
    cmd_file = Path(cmd_arg.split('=', 1)[1])
    for line in cmd_file.read_text(encoding='utf-8').splitlines():
        m_out = re.search(r'-Output=(\\S+)', line)
        m_resp = re.search(r'-ResponseFile=(\\S+)', line)
        if not m_out:
            continue
        out_utoc = Path(m_out.group(1))
        out_utoc.parent.mkdir(parents=True, exist_ok=True)
        resp_text = Path(m_resp.group(1)).read_text(encoding='utf-8').strip() if m_resp else ''
        if not resp_text:
            raise SystemExit(2)
        out_utoc.write_bytes(b'UTOC:' + resp_text.encode('utf-8'))
        out_utoc.with_suffix('.ucas').write_bytes(b'UCAS:' + resp_text.encode('utf-8'))
    raise SystemExit(0)

if args:
    out_pak = Path(args[0])
    out_pak.parent.mkdir(parents=True, exist_ok=True)
    create_arg = next((a for a in args[1:] if a.startswith('-Create=')), '')
    resp_text = Path(create_arg.split('=', 1)[1]).read_text(encoding='utf-8') if create_arg else ''
    out_pak.write_bytes(b'PAK:' + resp_text.encode('utf-8'))
    raise SystemExit(0)
"""
    path.write_text(script, encoding="utf-8")
    return path


class TestOssIoMissingUtocFix(unittest.TestCase):
    def test_compact_overflow_rebuilt_base_never_creates_bare_pak(self):
        """复现 BUG-009：旧 Part000 同时包含容器资产与大量伴生文件，compact 拆分后严禁产生无 .utoc 裸 .pak。"""
        mb = 1024 * 1024
        sources = [
            _src("Engine/Content/A.uasset", 1 * mb),
            _src("Engine/Content/A.uexp", 1 * mb),
            _src("Engine/Content/B.uasset", 1 * mb),
            _src("Engine/Content/B.uexp", 1 * mb),
            _src("Engine/Config/BaseEngine.ini", 1 * mb),
            _src("WH_YueJinC4/AssetRegistry.bin", 1 * mb),
            _src("WH_YueJinC4/Config/DefaultEngine.ini", 1 * mb, tag="v2"),
            _src("WH_YueJinC4/Content/Fonts/BigFont.ufont", 1 * mb),
            _src("WH_YueJinC4/WH_YueJinC4.uproject", 512),
        ]
        # 模拟旧版 full 打包把全部容器和伴生文件堆进 Part000（总计约 7 MB > split_size_mb=2）
        prev_files = {
            s.rel: FileRecord(s.size, s.sha1 if s.rel != "WH_YueJinC4/Config/DefaultEngine.ini" else "0" * 40)
            for s in sources
        }
        previous = PakManifest(
            mode="io",
            split_size_mb=2,
            paks=[
                PakEntry(
                    id="WH_YueJinC4-Windows_Part000",
                    artifacts=[
                        "WH_YueJinC4/Content/Paks/WH_YueJinC4-Windows_Part000.pak",
                        "WH_YueJinC4/Content/Paks/WH_YueJinC4-Windows_Part000.ucas",
                        "WH_YueJinC4/Content/Paks/WH_YueJinC4-Windows_Part000.utoc",
                    ],
                    files=prev_files,
                    role="base",
                    patch_seq=0,
                )
            ],
            global_artifacts=[
                "WH_YueJinC4/Content/Paks/global.ucas",
                "WH_YueJinC4/Content/Paks/global.utoc",
            ],
            io_response_version=2,
        )

        plan = plan_pack("WH_YueJinC4", sources, previous, PackConfig(pack_mode="io", strategy="compact", split_size_mb=2))
        self.assertTrue(plan.manifest.paks)
        for entry in plan.manifest.paks:
            self.assertTrue(entry.is_container, f"{entry.id} 缺少 .utoc 配对容器: {entry.artifacts}")
            self.assertTrue(any(a.endswith(".utoc") for a in entry.artifacts))
            self.assertTrue(any(a.endswith(".ucas") for a in entry.artifacts))
            self.assertTrue(any(a.endswith(".pak") for a in entry.artifacts))
        check_io_container_integrity(plan.manifest)
        verify_effective_records(plan.manifest, sources)
        self.assertIn("WH_YueJinC4/WH_YueJinC4.uproject", plan.manifest.effective_files())

    def test_compact_self_heals_existing_damaged_manifest_with_bare_pak(self):
        """已有历史 PakManifest 已受 BUG-009 污染（存在无 .utoc 的 Part172.pak），再次 compact 应自动吸收并删除旧裸 .pak。"""
        sources = [
            _src("WH_YueJinC4/Content/Map.umap", 4096),
            _src("WH_YueJinC4/Content/Map.uexp", 4096),
            _src("WH_YueJinC4/WH_YueJinC4.uproject", 512),
            _src("WH_YueJinC4/AssetRegistry.bin", 2048),
        ]
        by_rel = {s.rel: FileRecord(s.size, s.sha1) for s in sources}
        previous = PakManifest(
            mode="io",
            split_size_mb=1,
            paks=[
                PakEntry(
                    id="WH_YueJinC4-Windows_Part000",
                    artifacts=[
                        "WH_YueJinC4/Content/Paks/WH_YueJinC4-Windows_Part000.pak",
                        "WH_YueJinC4/Content/Paks/WH_YueJinC4-Windows_Part000.ucas",
                        "WH_YueJinC4/Content/Paks/WH_YueJinC4-Windows_Part000.utoc",
                    ],
                    files={k: by_rel[k] for k in ("WH_YueJinC4/Content/Map.umap", "WH_YueJinC4/Content/Map.uexp")},
                    role="base",
                ),
                PakEntry(
                    id="WH_YueJinC4-Windows_Part172",
                    artifacts=["WH_YueJinC4/Content/Paks/WH_YueJinC4-Windows_Part172.pak"],
                    files={k: by_rel[k] for k in ("WH_YueJinC4/WH_YueJinC4.uproject", "WH_YueJinC4/AssetRegistry.bin")},
                    role="base",
                ),
            ],
            global_artifacts=[
                "WH_YueJinC4/Content/Paks/global.ucas",
                "WH_YueJinC4/Content/Paks/global.utoc",
            ],
            io_response_version=2,
        )

        plan = plan_pack("WH_YueJinC4", sources, previous, PackConfig(pack_mode="io", strategy="compact", split_size_mb=1))
        self.assertEqual([e.id for e in plan.manifest.paks], ["WH_YueJinC4-Windows_Part000"])
        self.assertTrue(plan.manifest.paks[0].is_container)
        self.assertIn("WH_YueJinC4/Content/Paks/WH_YueJinC4-Windows_Part172.pak", plan.deletions)
        self.assertIn("WH_YueJinC4-Windows_Part000", plan.rebuilt_ids)
        check_io_container_integrity(plan.manifest)
        verify_effective_records(plan.manifest, sources)

    def test_compact_entry_loses_all_container_assets_migrates_companions(self):
        """当某容器分包的全部资产被删空、仅剩伴生文件时，compact 应将残余伴生文件迁入其他容器分包而非保留裸 .pak。"""
        s_keep_uasset = _src("Demo/Content/Keep.uasset", 4096)
        s_keep_uexp = _src("Demo/Content/Keep.uexp", 4096)
        s_del_uasset = _src("Demo/Content/Del.uasset", 4096)
        s_del_uexp = _src("Demo/Content/Del.uexp", 4096)
        s_uproj = _src("Demo/Demo.uproject", 512)
        previous = PakManifest(
            mode="io",
            split_size_mb=1,
            paks=[
                PakEntry(
                    id="Demo-Windows_Part000",
                    artifacts=[
                        "Demo/Content/Paks/Demo-Windows_Part000.pak",
                        "Demo/Content/Paks/Demo-Windows_Part000.ucas",
                        "Demo/Content/Paks/Demo-Windows_Part000.utoc",
                    ],
                    files={
                        s_keep_uasset.rel: FileRecord(s_keep_uasset.size, s_keep_uasset.sha1),
                        s_keep_uexp.rel: FileRecord(s_keep_uexp.size, s_keep_uexp.sha1),
                    },
                ),
                PakEntry(
                    id="Demo-Windows_Part001",
                    artifacts=[
                        "Demo/Content/Paks/Demo-Windows_Part001.pak",
                        "Demo/Content/Paks/Demo-Windows_Part001.ucas",
                        "Demo/Content/Paks/Demo-Windows_Part001.utoc",
                    ],
                    files={
                        s_del_uasset.rel: FileRecord(s_del_uasset.size, s_del_uasset.sha1),
                        s_del_uexp.rel: FileRecord(s_del_uexp.size, s_del_uexp.sha1),
                        s_uproj.rel: FileRecord(s_uproj.size, s_uproj.sha1),
                    },
                ),
            ],
            global_artifacts=["Demo/Content/Paks/global.ucas", "Demo/Content/Paks/global.utoc"],
            io_response_version=2,
        )

        remaining = [s_keep_uasset, s_keep_uexp, s_uproj]
        plan = plan_pack("Demo", remaining, previous, PackConfig(pack_mode="io", strategy="compact", split_size_mb=1))
        self.assertEqual([e.id for e in plan.manifest.paks], ["Demo-Windows_Part000"])
        self.assertIn(s_uproj.rel, plan.manifest.paks[0].files)
        self.assertTrue(plan.manifest.paks[0].is_container)
        check_io_container_integrity(plan.manifest)
        verify_effective_records(plan.manifest, remaining)

    def test_compact_new_companion_when_all_paks_full_attaches_to_container(self):
        """所有既有分包已满时新增伴生文件，compact 仍必须将其挂入已有容器分包而非新建无 .utoc 裸 .pak。"""
        mb = 1024 * 1024
        s_a1 = _src("Demo/Content/A.uasset", mb)
        s_a2 = _src("Demo/Content/A.uexp", mb)
        s_new_font = _src("Demo/Content/Fonts/New.ufont", 512 * 1024)
        previous = PakManifest(
            mode="io",
            split_size_mb=1,
            paks=[
                PakEntry(
                    id="Demo-Windows_Part000",
                    artifacts=[
                        "Demo/Content/Paks/Demo-Windows_Part000.pak",
                        "Demo/Content/Paks/Demo-Windows_Part000.ucas",
                        "Demo/Content/Paks/Demo-Windows_Part000.utoc",
                    ],
                    files={
                        s_a1.rel: FileRecord(s_a1.size, s_a1.sha1),
                        s_a2.rel: FileRecord(s_a2.size, s_a2.sha1),
                    },
                ),
            ],
            global_artifacts=["Demo/Content/Paks/global.ucas", "Demo/Content/Paks/global.utoc"],
            io_response_version=2,
        )
        sources = [s_a1, s_a2, s_new_font]
        plan = plan_pack("Demo", sources, previous, PackConfig(pack_mode="io", strategy="compact", split_size_mb=1))
        self.assertEqual(len(plan.manifest.paks), 1)
        self.assertTrue(plan.manifest.paks[0].is_container)
        self.assertIn(s_new_font.rel, plan.manifest.paks[0].files)
        check_io_container_integrity(plan.manifest)
        verify_effective_records(plan.manifest, sources)

    def test_patch_companion_only_attaches_smallest_container_anchor(self):
        """IoStore 模式下仅修改非资产文件执行 patch 时，应自动附带最小容器资产以生成 .utoc。"""
        base_sources = [
            _src("Demo/Content/Large.uasset", 100_000),
            _src("Demo/Content/Large.uexp", 100_000),
            _src("Demo/Content/Tiny.uasset", 128),
            _src("Demo/Content/Tiny.uexp", 64),
            _src("Demo/Config/DefaultEngine.ini", 256, tag="v1"),
            _src("Demo/Demo.uproject", 256, tag="v1"),
        ]
        full_plan = plan_pack("Demo", base_sources, None, PackConfig(pack_mode="io", strategy="full", split_size_mb=256))
        check_io_container_integrity(full_plan.manifest)

        # 仅改动 DefaultEngine.ini（无任何 .uasset/.umap 变更）
        updated_sources = [
            _src("Demo/Content/Large.uasset", 100_000),
            _src("Demo/Content/Large.uexp", 100_000),
            _src("Demo/Content/Tiny.uasset", 128),
            _src("Demo/Content/Tiny.uexp", 64),
            _src("Demo/Config/DefaultEngine.ini", 300, tag="v2"),
            _src("Demo/Demo.uproject", 256, tag="v1"),
        ]
        patch_plan = plan_pack("Demo", updated_sources, full_plan.manifest, PackConfig(pack_mode="io", strategy="patch", split_size_mb=256))
        patch_entries = [e for e in patch_plan.manifest.paks if e.role == "patch"]
        self.assertEqual(len(patch_entries), 1)
        patch_entry = patch_entries[0]
        self.assertTrue(patch_entry.is_container)
        self.assertTrue(any(a.endswith(".utoc") for a in patch_entry.artifacts))
        self.assertIn("Demo/Content/Tiny.uasset", patch_entry.files)
        self.assertIn("Demo/Config/DefaultEngine.ini", patch_entry.files)
        self.assertNotIn("Demo/Content/Large.uasset", patch_entry.files)
        # plan.modified 仅记录真实变更文件，不误报锚点资产
        self.assertEqual(patch_plan.modified, ["Demo/Config/DefaultEngine.ini"])
        self.assertTrue(any(".utoc" in w for w in patch_plan.warnings))
        check_io_container_integrity(patch_plan.manifest)
        verify_effective_records(patch_plan.manifest, updated_sources)

    def test_guard_rejects_missing_utoc_in_io_mode_but_allows_pak_mode(self):
        bad_io = PakManifest(
            mode="io",
            split_size_mb=256,
            paks=[
                PakEntry("Demo-Windows_Part000", ["Demo/Content/Paks/Demo-Windows_Part000.pak", "Demo/Content/Paks/Demo-Windows_Part000.utoc", "Demo/Content/Paks/Demo-Windows_Part000.ucas"]),
                PakEntry("Demo-Windows_Part172", ["Demo/Content/Paks/Demo-Windows_Part172.pak"]),
            ],
            global_artifacts=["Demo/Content/Paks/global.ucas", "Demo/Content/Paks/global.utoc"],
        )
        with self.assertRaises(PackError) as ctx:
            check_io_container_integrity(bad_io)
        self.assertEqual(ctx.exception.code, "ERR_IO_MISSING_UTOC")
        self.assertEqual(ctx.exception.details, ["Demo-Windows_Part172"])

        classic_pak = PakManifest(
            mode="pak",
            split_size_mb=256,
            paks=[PakEntry("Demo-Windows_Part000", ["Demo/Content/Paks/Demo-Windows_Part000.pak"])],
        )
        check_io_container_integrity(classic_pak)

    def test_pipeline_end_to_end_compact_and_companion_only_patch_with_fake_unrealpak(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project_root = root / "Demo"
            cooked_dir = project_root / "Saved" / "Cooked" / "Windows"
            build_dir = project_root / "Windows"
            release_dir = project_root / "Release"
            engine_dir = root / "EngineRoot"

            project_root.mkdir(parents=True, exist_ok=True)
            (project_root / "Demo.uproject").write_text(json.dumps({"FileVersion": 3, "Plugins": []}), encoding="utf-8")
            (project_root / "Config").mkdir(parents=True, exist_ok=True)
            (project_root / "Config" / "DefaultEngine.ini").write_text("[/Script/Engine.Engine]\nA=1\n", encoding="utf-8")
            (engine_dir / "Engine" / "Config").mkdir(parents=True, exist_ok=True)
            (engine_dir / "Engine" / "Config" / "BaseEngine.ini").write_text("[Core]\nB=1\n", encoding="utf-8")

            meta = cooked_dir / "Demo" / "Metadata"
            meta.mkdir(parents=True, exist_ok=True)
            (meta / "packagestore.manifest").write_text("{}", encoding="utf-8")
            (meta / "scriptobjects.bin").write_bytes(b"script")
            (meta / "DevelopmentAssetRegistry.bin").write_bytes(b"devreg")

            (cooked_dir / "Demo" / "Content").mkdir(parents=True, exist_ok=True)
            (cooked_dir / "Demo" / "Content" / "Tiny.uasset").write_bytes(b"A" * 512)
            (cooked_dir / "Demo" / "Content" / "Tiny.uexp").write_bytes(b"E" * 256)
            (cooked_dir / "Demo" / "AssetRegistry.bin").write_bytes(b"REG" * 200)

            build_dir.mkdir(parents=True, exist_ok=True)
            (build_dir / "Demo.exe").write_bytes(b"MZ")
            (build_dir / "Manifest_NonUFSFiles_Win64.txt").write_text("Demo.exe\t2026-12-07T00:00:00Z\n", encoding="utf-8")
            (build_dir / "Manifest_UFSFiles_Win64.txt").write_text(
                "\n".join([
                    "Engine/Config/BaseEngine.ini\t2026-12-07T00:00:00Z",
                    "Demo/Demo.uproject\t2026-12-07T00:00:00Z",
                    "Demo/Config/DefaultEngine.ini\t2026-12-07T00:00:00Z",
                    "Demo/AssetRegistry.bin\t2026-12-07T00:00:00Z",
                    "Demo/Content/Tiny.uasset\t2026-12-07T00:00:00Z",
                    "Demo/Content/Tiny.uexp\t2026-12-07T00:00:00Z",
                ]) + "\n",
                encoding="utf-8",
            )
            fake_upak = _create_fake_unrealpak(root / "fake_unrealpak.py")

            # 1) Full 打包
            res_full = run_pack_pipeline(PackRequest(
                project_root=project_root,
                build_dir=build_dir,
                cooked_dir=cooked_dir,
                release_dir=release_dir,
                engine_dir=engine_dir,
                unrealpak=fake_upak,
                pack_mode="io",
                strategy="full",
                split_size_mb=1,
            ))
            self.assertEqual(res_full.effective_strategy, "full")

            # 2) 仅修改 DefaultEngine.ini，执行 patch：应生成带 .utoc/.ucas 的 Patch_1_P
            (project_root / "Config" / "DefaultEngine.ini").write_text("[/Script/Engine.Engine]\nA=2\n", encoding="utf-8")
            res_patch = run_pack_pipeline(PackRequest(
                project_root=project_root,
                build_dir=build_dir,
                cooked_dir=cooked_dir,
                release_dir=release_dir,
                engine_dir=engine_dir,
                unrealpak=fake_upak,
                pack_mode="io",
                strategy="patch",
                split_size_mb=1,
                force_full_hash=True,
            ))
            self.assertEqual(res_patch.effective_strategy, "patch")
            paks_dir = release_dir / "Demo" / "Content" / "Paks"
            self.assertTrue((paks_dir / "Demo-Windows_Patch_1_P.pak").is_file())
            self.assertTrue((paks_dir / "Demo-Windows_Patch_1_P.utoc").is_file())
            self.assertTrue((paks_dir / "Demo-Windows_Patch_1_P.ucas").is_file())

            # 3) 执行 compact：所有生成的 .pak 均必须有同名 .utoc
            res_compact = run_pack_pipeline(PackRequest(
                project_root=project_root,
                build_dir=build_dir,
                cooked_dir=cooked_dir,
                release_dir=release_dir,
                engine_dir=engine_dir,
                unrealpak=fake_upak,
                pack_mode="io",
                strategy="compact",
                split_size_mb=1,
                force_full_hash=True,
            ))
            self.assertEqual(res_compact.effective_strategy, "compact")
            manifest = PakManifest.load(release_dir / "PakManifest.json")
            self.assertIsNotNone(manifest)
            check_io_container_integrity(manifest)
            for pak_file in paks_dir.glob("*.pak"):
                self.assertTrue(pak_file.with_suffix(".utoc").is_file(), f"磁盘上缺少同名 .utoc: {pak_file.name}")


if __name__ == "__main__":
    unittest.main()
