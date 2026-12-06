"""UUL plugin entry; GUI imports remain lazy so the CLI needs no Qt or host."""
from functools import lru_cache


@lru_cache(maxsize=1)
def _plugin_class():
    from launcher.plugin_api import LauncherPlugin, PluginInfo

    class OssPublisherPlugin(LauncherPlugin):
        info = PluginInfo(
            id='oss.publisher', name='OSS 发布管理',
            description='扫描 UE Release 目录、对比分包差异并原子发布至阿里云 OSS/CDN',
            version='0.1.0', order=7,
        )

        def __init__(self):
            self.context = None
            self.page = None
            self.service = None

        def create_widget(self, context):
            from .page import OssPublisherPage
            from .service import OssPublisherService
            self.context = context
            self.page = OssPublisherPage(context)
            self.service = OssPublisherService(lambda: self.page)
            context.register_service('oss.publisher', self.service, owner_id=self.info.id)
            return self.page

        def shutdown(self):
            if self.context is not None:
                self.context.unregister_owner(self.info.id)
            if self.page is not None:
                self.page.shutdown()

    return OssPublisherPlugin


def create_plugin():
    return _plugin_class()()


def __getattr__(name):
    if name == 'OssPublisherPlugin':
        return _plugin_class()
    raise AttributeError(name)
