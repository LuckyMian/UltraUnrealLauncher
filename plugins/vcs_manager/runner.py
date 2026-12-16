"""基于 QProcess 的异步命令行执行器，支持流式日志、超时与安全终止。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Callable

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

from launcher.process_utils import ProcessTreeJob, terminate_process_tree


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str
    stdout_bytes: bytes
    stderr_bytes: bytes
    cancelled: bool = False
    timed_out: bool = False
    failed_to_start: bool = False
    error_message: str = ""

    @property
    def ok(self) -> bool:
        return not self.cancelled and not self.timed_out and not self.failed_to_start and self.exit_code == 0


class CommandRunner(QObject):
    output_line = Signal(str, str)
    progress_chunk = Signal(str, int)

    _TRANSMIT_PREFIX = "Transmitting file data "

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._process = QProcess(self)
        self._process.started.connect(self._on_started)
        self._process.readyReadStandardOutput.connect(self._on_stdout)
        self._process.readyReadStandardError.connect(self._on_stderr)
        self._process.finished.connect(self._on_finished)
        self._process.errorOccurred.connect(self._on_error)
        self._job: ProcessTreeJob | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        self._callback: Callable[[CommandResult], None] | None = None
        self._encoding = "utf-8"
        self._stream_output = True
        self._stdout_chunks: list[bytes] = []
        self._stderr_chunks: list[bytes] = []
        self._stdout_line_buf = ""
        self._stderr_line_buf = ""
        self._stdout_transmit_dots = 0
        self._cancelled = False
        self._timed_out = False
        self._done = True
        self._cleanup_paths: list[str] = []

    def is_running(self) -> bool:
        return self._process.state() != QProcess.ProcessState.NotRunning

    def run(self, program: str, args: list[str], callback: Callable[[CommandResult], None], *, working_dir: str = "", encoding: str = "utf-8", stream_output: bool = True, timeout_ms: int = 300000, close_stdin_with_newline: bool = False, cleanup_paths: list[str] | None = None) -> None:
        if self.is_running():
            raise RuntimeError("已有命令正在执行中")
        self._callback = callback
        self._encoding = encoding
        self._stream_output = stream_output
        self._stdout_chunks = []
        self._stderr_chunks = []
        self._stdout_line_buf = ""
        self._stderr_line_buf = ""
        self._stdout_transmit_dots = 0
        self._cancelled = False
        self._timed_out = False
        self._done = False
        self._cleanup_paths = list(cleanup_paths or [])
        if working_dir:
            self._process.setWorkingDirectory(working_dir)
        self._process.start(program, args)
        if close_stdin_with_newline and self._process.waitForStarted(3000):
            self._process.write(b"\r\n")
            self._process.closeWriteChannel()
        if timeout_ms > 0:
            self._timer.start(timeout_ms)

    def _cleanup_temp_files(self) -> None:
        paths = self._cleanup_paths
        self._cleanup_paths = []
        for raw in paths:
            if not raw:
                continue
            try:
                Path(raw).unlink(missing_ok=True)
            except OSError:
                pass

    def _on_started(self) -> None:
        self._release_job()
        pid = int(self._process.processId() or 0)
        if pid > 0:
            job = ProcessTreeJob()
            job.assign_pid(pid)
            self._job = job

    def _release_job(self) -> None:
        job = self._job
        self._job = None
        if job is not None:
            job.close()

    def _kill_process_tree(self) -> None:
        pid = int(self._process.processId() or 0)
        job = self._job
        self._job = None
        if pid > 0 or job is not None:
            terminate_process_tree(pid, job=job)
        if self.is_running():
            self._process.kill()

    def cancel(self) -> None:
        if not self.is_running():
            self._release_job()
            self._cleanup_temp_files()
            return
        self._cancelled = True
        self._timer.stop()
        self._kill_process_tree()

    def shutdown(self) -> None:
        self._callback = None
        self._timer.stop()
        if self.is_running():
            self._cancelled = True
            self._kill_process_tree()
            self._process.waitForFinished(1500)
        else:
            self._release_job()
        self._cleanup_temp_files()

    def _on_stdout(self) -> None:
        data = bytes(self._process.readAllStandardOutput())
        if not data:
            return
        self._stdout_chunks.append(data)
        self._consume_stream(data, is_stdout=True)

    def _on_stderr(self) -> None:
        data = bytes(self._process.readAllStandardError())
        if not data:
            return
        self._stderr_chunks.append(data)
        self._consume_stream(data, is_stdout=False)

    def _consume_stream(self, data: bytes, *, is_stdout: bool) -> None:
        if not self._stream_output:
            return
        text = data.decode(self._encoding, errors="replace")
        if is_stdout:
            self._stdout_line_buf += text
            self._drain_complete_lines(is_stdout=True)
            self._emit_transmit_progress()
        else:
            self._stderr_line_buf += text
            self._drain_complete_lines(is_stdout=False)

    def _emit_transmit_progress(self) -> None:
        prefix_index = self._stdout_line_buf.find(self._TRANSMIT_PREFIX)
        if prefix_index < 0:
            return
        after = self._stdout_line_buf[prefix_index + len(self._TRANSMIT_PREFIX):]
        match = re.match(r"\.+", after)
        count = len(match.group(0)) if match else 0
        delta = count - self._stdout_transmit_dots
        if delta > 0:
            self._stdout_transmit_dots = count
            self.progress_chunk.emit("transmit_dots", delta)

    def _drain_complete_lines(self, *, is_stdout: bool) -> None:
        attr = "_stdout_line_buf" if is_stdout else "_stderr_line_buf"
        level = "LOG" if is_stdout else "WARNING"
        buffer = getattr(self, attr)
        parts = buffer.split("\n")
        setattr(self, attr, parts.pop())
        for line in parts:
            self._emit_line(line.rstrip("\r"), level, is_stdout=is_stdout)

    def _emit_line(self, line: str, level: str, *, is_stdout: bool) -> None:
        if not self._stream_output or not line:
            return
        if is_stdout and self._TRANSMIT_PREFIX in line:
            prefix_index = line.find(self._TRANSMIT_PREFIX)
            after = line[prefix_index + len(self._TRANSMIT_PREFIX):]
            match = re.match(r"(\.+)(.*)$", after)
            if match:
                total_dots = len(match.group(1))
                delta = total_dots - self._stdout_transmit_dots
                if delta > 0:
                    self.progress_chunk.emit("transmit_dots", delta)
                self.output_line.emit(f"文件数据传输完成（共 {total_dots} 项）。", level)
                self._stdout_transmit_dots = 0
                return
        self.output_line.emit(line, level)

    def _flush_line_buffers(self) -> None:
        if self._stdout_line_buf:
            self._emit_line(self._stdout_line_buf.rstrip("\r"), "LOG", is_stdout=True)
        if self._stderr_line_buf:
            self._emit_line(self._stderr_line_buf.rstrip("\r"), "WARNING", is_stdout=False)
        self._stdout_line_buf = ""
        self._stderr_line_buf = ""

    def _on_timeout(self) -> None:
        if self.is_running():
            self._timed_out = True
            self._kill_process_tree()

    def _on_error(self, error: QProcess.ProcessError) -> None:
        if self._done:
            return
        if error == QProcess.ProcessError.FailedToStart:
            self._timer.stop()
            self._done = True
            self._release_job()
            self._cleanup_temp_files()
            cb = self._callback
            self._callback = None
            if cb is not None:
                cb(CommandResult(exit_code=-1, stdout="", stderr=self._process.errorString(), stdout_bytes=b"", stderr_bytes=b"", failed_to_start=True, error_message=self._process.errorString()))

    def _on_finished(self, exit_code: int, _status: QProcess.ExitStatus) -> None:
        if self._done:
            return
        self._timer.stop()
        self._on_stdout()
        self._on_stderr()
        self._flush_line_buffers()
        self._done = True
        self._release_job()
        self._cleanup_temp_files()
        out_bytes = b"".join(self._stdout_chunks)
        err_bytes = b"".join(self._stderr_chunks)
        result = CommandResult(exit_code=exit_code, stdout=out_bytes.decode(self._encoding, errors="replace"), stderr=err_bytes.decode(self._encoding, errors="replace"), stdout_bytes=out_bytes, stderr_bytes=err_bytes, cancelled=self._cancelled, timed_out=self._timed_out)
        cb = self._callback
        self._callback = None
        if cb is not None:
            cb(result)
