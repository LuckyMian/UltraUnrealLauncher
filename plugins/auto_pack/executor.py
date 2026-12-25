"""自动打包对外接口。启动、恢复和互斥判断均在控制器所属线程串行执行。"""
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from .models import PipelineConfig, StepId, publication_preset
from .timing_estimator import estimate_pipeline_plan


class PackExecutor(QObject):
    busy_changed = Signal(bool)
    step = Signal(str, str, str, dict)
    estimate = Signal(float)
    finished = Signal(str, str)

    def __init__(self, context, controller):
        super().__init__(controller)
        self.context = context
        self.controller = controller
        controller.running_changed.connect(self._running)
        controller.step_updated.connect(self._step)
        controller.plan_updated.connect(self._plan)
        controller.calibrated.connect(self.estimate)
        controller.completed.connect(self._finished)

    @property
    def busy(self):
        return self.controller.thread is not None or self.controller.paused

    def available(self):
        return all(self.context.get_service(name) is not None for name in (
            'oss.publisher', 'vcs.checker', 'engine.discovery', 'engine.toolchains'))

    def prepare(self, url, online):
        oss = self.context.get_service('oss.publisher')
        matches = [p for p in oss.list_presets() if str(p.get('svn_url') or '').rstrip('/') == url]
        if len(matches) > 1:
            raise ValueError('同一仓库存在多个预设')
        preset = dict(matches[0] if matches else oss.preview_preset_from_reference(url)['preset'])
        if not Path(preset.get('project_root') or '').is_absolute() or not str(preset.get('local_store_dir') or '').strip():
            raise ValueError('缺少工程目录或本地存储目录')
        preset = publication_preset(preset, online)
        preset['svn_url'] = url
        if online:
            preset['storage_provider'] = 'dogecloud'
        config = PipelineConfig(unattended=True, preset_id=preset.get('id', ''), project_pull_only=True)
        plan = estimate_pipeline_plan(config, preset, history_store=self.controller.timing_store)
        return preset, config, plan.planned_total_sec

    def try_start(self, preset, config):
        if QThread.currentThread() != self.thread() or self.busy or not self.available():
            return False
        return self.controller.start(preset, config)

    def _running(self, running):
        self.busy_changed.emit(running or self.busy)

    def _step(self, number, status, details):
        step = StepId(number)
        self.step.emit(step.name, step.label, status, details)

    def _plan(self, plan):
        self.estimate.emit(plan['planned_total_sec'])

    def _finished(self, result):
        number = result.get('interrupted_step')
        label = StepId(number).label if number is not None else '自动打包'
        status = 'paused' if self.controller.paused else ('success' if result.get('ok') else 'failed')
        self.finished.emit(status, label)
