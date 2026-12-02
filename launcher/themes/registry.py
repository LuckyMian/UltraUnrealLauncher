"""PyDracula 风格皮肤元数据与自动扫描注册表。

基于 Wanderson M. Pimenta 的 Modern_GUI_PyDracula_PySide6_or_PyQt6（MIT License）
视觉架构扩展，支持内置多套 PyDracula 皮肤与用户自定义 .qss 皮肤包。
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re

THEMES_ROOT = Path(__file__).resolve().parent
SKINS_DIR = THEMES_ROOT / "skins"
ICONS_DIR = THEMES_ROOT / "icons"
DEFAULT_SKIN_ID = "py_dracula_dark"


def default_user_skins_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / "AppData/Local"
    return base / "UltraUnrealLauncher" / "skins"


@dataclass(frozen=True)
class SkinInfo:
    id: str
    name: str
    description: str
    category: str  # "dark" | "light"
    source: str  # "official" | "builtin" | "custom"
    qss_path: Path
    preview_colors: tuple[str, str, str, str]  # (bg, sidebar, accent, text)


BUILTIN_SKIN_SPECS: tuple[dict[str, object], ...] = (
    {
        "id": "py_dracula_dark",
        "name": "PyDracula Classic Dark",
        "description": "PyDracula 官方经典吸血鬼暗紫风格，深灰紫底色搭配粉紫高亮，层次分明。",
        "category": "dark",
        "source": "official",
        "filename": "py_dracula_dark.qss",
        "preview_colors": ("#282a36", "#21252b", "#ff79c6", "#f8f8f2"),
    },
    {
        "id": "py_dracula_light",
        "name": "PyDracula Classic Light",
        "description": "PyDracula 官方明亮紫白风格，清爽浅色工作区搭配紫灰侧边栏，日间办公高可读。",
        "category": "light",
        "source": "official",
        "filename": "py_dracula_light.qss",
        "preview_colors": ("#f8f8f2", "#6272a4", "#bd93f9", "#282a36"),
    },
    {
        "id": "py_dracula_cyberpunk",
        "name": "PyDracula Cyberpunk",
        "description": "霓虹赛博暗黑风格，深空午夜蓝底色搭配赛博青与电光玫红高亮。",
        "category": "dark",
        "source": "builtin",
        "filename": "py_dracula_cyberpunk.qss",
        "preview_colors": ("#141622", "#0d0f18", "#00e5ff", "#e9f1ff"),
    },
    {
        "id": "py_dracula_unreal",
        "name": "PyDracula Unreal Pro",
        "description": "贴合 Unreal Engine 5 编辑器的专业深灰风格，沉稳中性灰搭配 UE 蓝高亮。",
        "category": "dark",
        "source": "builtin",
        "filename": "py_dracula_unreal.qss",
        "preview_colors": ("#1e1e1e", "#151515", "#0078d4", "#ebebeb"),
    },
    {
        "id": "py_dracula_nord",
        "name": "PyDracula Nordic Frost",
        "description": "北欧极光冷灰蓝风格，柔和低对比不刺眼，适合长时间编译与发布值守。",
        "category": "dark",
        "source": "builtin",
        "filename": "py_dracula_nord.qss",
        "preview_colors": ("#2e3440", "#242933", "#88c0d0", "#eceff4"),
    },
    {
        "id": "py_dracula_emerald",
        "name": "PyDracula Emerald Slate",
        "description": "深林翡翠暗绿风格，冷静的深墨绿面板搭配鲜活翡翠绿焦点色。",
        "category": "dark",
        "source": "builtin",
        "filename": "py_dracula_emerald.qss",
        "preview_colors": ("#16201e", "#101816", "#2ecc71", "#eaf5f2"),
    },
)


def _extract_hex_colors(text: str) -> list[str]:
    found = re.findall(r"#[0-9a-fA-F]{6}\b", text)
    unique: list[str] = []
    for item in found:
        lower = item.lower()
        if lower not in unique:
            unique.append(lower)
        if len(unique) >= 4:
            break
    return unique


def _guess_category(text: str, stem: str) -> str:
    lower_name = stem.lower()
    if "light" in lower_name or "day" in lower_name or "white" in lower_name:
        return "light"
    if "#f8f8f2" in text.lower() and "background-color: #f8f8f2" in text.lower():
        return "light"
    return "dark"


class SkinRegistry:
    """管理内置与用户自定义 PyDracula QSS 皮肤。"""

    def __init__(
        self,
        builtin_dir: Path | None = None,
        user_dir: Path | None = None,
    ) -> None:
        self.builtin_dir = Path(builtin_dir) if builtin_dir is not None else SKINS_DIR
        self.user_dir = Path(user_dir) if user_dir is not None else default_user_skins_dir()
        self._skins: dict[str, SkinInfo] = {}
        self.reload()

    def reload(self) -> list[SkinInfo]:
        skins: dict[str, SkinInfo] = {}
        for spec in BUILTIN_SKIN_SPECS:
            qss_path = self.builtin_dir / str(spec["filename"])
            if not qss_path.is_file():
                continue
            skin = SkinInfo(
                id=str(spec["id"]),
                name=str(spec["name"]),
                description=str(spec["description"]),
                category=str(spec["category"]),
                source=str(spec["source"]),
                qss_path=qss_path,
                preview_colors=tuple(spec["preview_colors"]),  # type: ignore[arg-type]
            )
            skins[skin.id] = skin

        if self.user_dir.is_dir():
            for qss_path in sorted(self.user_dir.glob("*.qss"), key=lambda p: p.name.lower()):
                stem = qss_path.stem.strip()
                if not stem:
                    continue
                skin_id = f"custom:{stem}" if stem in skins else stem
                try:
                    content = qss_path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                colors = _extract_hex_colors(content)
                while len(colors) < 4:
                    colors.append(("#282a36", "#21252b", "#bd93f9", "#f8f8f2")[len(colors)])
                pretty_name = stem.replace("_", " ").replace("-", " ").title()
                skins[skin_id] = SkinInfo(
                    id=skin_id,
                    name=pretty_name,
                    description=f"用户自定义 QSS 皮肤（{qss_path.name}）",
                    category=_guess_category(content, stem),
                    source="custom",
                    qss_path=qss_path,
                    preview_colors=(colors[0], colors[1], colors[2], colors[3]),
                )

        self._skins = skins
        return self.list_skins()

    def list_skins(self) -> list[SkinInfo]:
        return list(self._skins.values())

    def get(self, skin_id: str) -> SkinInfo | None:
        return self._skins.get(skin_id)

    def resolve(self, skin_id: str) -> SkinInfo | None:
        if skin_id in self._skins:
            return self._skins[skin_id]
        if DEFAULT_SKIN_ID in self._skins:
            return self._skins[DEFAULT_SKIN_ID]
        return next(iter(self._skins.values()), None)
