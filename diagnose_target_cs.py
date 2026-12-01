r"""诊断 UE 工程 Source/*.Target.cs 在目标机上（含 DSE 加密环境）的 Python 读取情况。

用法：
    python diagnose_target_cs.py E:\HN_HaiShangYuanZi
"""

from pathlib import Path
import re
import sys


def inspect_file(path: Path) -> None:
    print(f"\n--- 文件: {path.name} ---")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        print(f"  [读取失败] OSError: {exc}")
        return

    print(f"  大小: {len(raw)} bytes")
    print(f"  前 32 字节 (hex): {raw[:32].hex(' ')}")
    ascii_preview = "".join(chr(b) if 32 <= b < 127 else "." for b in raw[:64])
    print(f"  前 64 字节 (ASCII): {ascii_preview}")

    decoded_text = None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(enc)
            print(f"  [{enc}] 解码成功")
            if decoded_text is None:
                decoded_text = text
        except UnicodeDecodeError as exc:
            print(f"  [{enc}] 解码失败: {exc}")

    if decoded_text is None:
        print("  [结论] 无法按 UTF-8 / GB18030 解码 -> 极可能是 DSE 加密密文或二进制文件！")
        return

    cleaned = re.sub(r"/\*.*?\*/|//[^\n]*", "", decoded_text, flags=re.S)
    matched = bool(re.search(r"\bType\s*=\s*TargetType\.Editor\s*;", cleaned))
    print(f"  匹配 TargetType.Editor: {matched}")
    if not matched:
        lines = [line.rstrip() for line in decoded_text.splitlines()[:15]]
        print("  文件前 15 行预览:")
        for idx, line in enumerate(lines, 1):
            print(f"    {idx:2d}: {line}")

    suffix_ok = path.name.endswith(".Target.cs")
    stem = path.name.removesuffix(".Target.cs") if suffix_ok else path.name
    name_ok = bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", stem))
    print(f"  精确后缀 '.Target.cs': {suffix_ok} | 提取名: {stem!r} | 合法标识符: {name_ok}")


def main() -> int:
    if len(sys.argv) < 2:
        raw_path = input("请输入 UE 工程根目录路径（例如 E:\\HN_HaiShangYuanZi）: ").strip().strip('"')
    else:
        raw_path = sys.argv[1].strip().strip('"')

    root = Path(raw_path).expanduser()
    print(f"Python: {sys.executable}")
    print(f"工程根目录: {root} (存在={root.is_dir()})")
    if not root.is_dir():
        return 1

    uprojects = sorted(root.glob("*.uproject"), key=lambda p: p.name.casefold())
    print(f".uproject 列表: {[p.name for p in uprojects]}")
    for up in uprojects:
        try:
            up_raw = up.read_bytes()
            up_raw.decode("utf-8-sig")
            print(f"  {up.name}: UTF-8 读取正常 ({len(up_raw)} bytes)")
        except Exception as exc:
            print(f"  {up.name}: 读取/解码异常 -> {exc} | hex={up_raw[:16].hex(' ')}")

    source = root / "Source"
    print(f"Source 目录: {source} (存在={source.is_dir()})")
    if source.is_dir():
        all_items = sorted(p.name for p in source.iterdir())
        print(f"Source 顶层项: {all_items}")
        target_files = sorted(
            (p for p in source.iterdir() if p.is_file() and p.name.casefold().endswith(".target.cs")),
            key=lambda p: p.name.casefold(),
        )
        print(f"找到 *.Target.cs (不区分大小写): {[p.name for p in target_files]}")
        for tf in target_files:
            inspect_file(tf)
    else:
        print("  [警告] 未找到 Source 目录！")

    binaries = root / "Binaries" / "Win64"
    if binaries.is_dir():
        receipts = sorted(p.name for p in binaries.glob("*.target"))
        print(f"\nBinaries/Win64/*.target: {receipts}")
    else:
        print(f"\nBinaries/Win64 不存在: {binaries}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
