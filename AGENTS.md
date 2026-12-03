# 项目开发约定

- 使用简体中文沟通及编写项目文档。
- 项目使用 Python 3.12、PySide6，所有 Python 调用使用项目 `.conda` 环境，并遵守 conda-python-env-skill。
- **跨工作区开发协作（如 OSS 上传下载插件 `plugins/oss_publisher/`）**：涉及跨工作区/多主机并行开发的模块（尤其是 `plugins/oss_publisher/`）时，**每次修改代码前**必须先编写或更新交接说明 MD 文档（如 `OSS_DEV_HANDOFF.md`），明确说明当前正在做什么、预计改动的文件范围与当前阶段，并**先将该 MD 文档提交并推送至远端**，通知其他工作区的 Agent/协作者后再进行代码修改；开发完成后同步更新该文档状态并推送。
- 启动器的所有业务功能均以独立插件模块开发，放在 `plugins/<插件目录>/` 中。
- 主程序及 `launcher/` 仅负责启动、窗口外壳、导航、插件接口及加载生命周期，不实现具体业务功能，也不硬编码具体插件。
- 插件遵循 `launcher/plugin_api.py` 的接口，由启动时扫描发现；增加插件不应要求修改主程序。
- **跨插件耦合检查**：每次新增功能或修改现有功能前，必须先检查涉及的跨插件依赖、共享服务及菜单扩展点耦合情况。禁止在插件模块顶层硬 `import` 其他业务插件（如 `from plugins.<other> import ...`）；跨插件数据/能力复用必须通过 `PluginContext` 的服务注册表（`register_service` / `get_service`），跨插件界面入口注入必须通过菜单/扩展点插槽（`register_menu_contributor` / `collect_menu_actions`）。任何可选依赖插件缺失、禁用或加载失败时，消费方不得报错，且不得显示对应扩展按钮或入口。
- 所有插件中的表格及多列表头均须支持鼠标拖动列边界调整列宽。使用 `QHeaderView.Interactive`，不以 `Fixed`、`Stretch` 或持续 `ResizeToContents` 锁定列宽；可设置合理初始宽度，刷新数据及切换页面时保留用户已调整的宽度，内容超出时允许横向滚动。
- 修改后验证插件加载、页面切换和相关业务交互；插件基础设施改动应运行 `tests/` 中的集成测试。
