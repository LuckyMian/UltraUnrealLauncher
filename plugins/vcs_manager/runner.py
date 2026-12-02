"""基于 QProcess 的异步命令行执行器，支持流式日志、超时与安全终止。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QObject, QProcess, QTimer, Signal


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
    output_line = Signal(str, str)  # (text, level)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._process = QProcess(self)
        self._process.readyReadStandardOutput.connect(self._on_stdout)
        self._process.readyReadStandardError.connect(self._on_stderr)
        self._process.finished.connect(self._on_finished)
        self._process.errorOccurred.connect(self._on_error)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

        self._callback: Callable[[CommandResult], None] | None = None
        self._encoding = "utf-8"
        self._stream_output = True
        self._stdout_chunks: list[bytes] = []
        self._stderr_chunks: list[bytes] = []
        self._cancelled = False
        self._timed_out = False
        self._done = True

    def is_running(self) -> bool:
        return self._process.state() != QProcess.ProcessState.NotRunning

    def run(
        self,
        program: str,
        args: list[str],
        callback: Callable[[CommandResult], None],
        *,
        working_dir: str = "",
        encoding: str = "utf-8",
        stream_output: bool = True,
        timeout_ms: int = 300000,
        close_stdin_with_newline: bool = False,
    ) -> None:
        if self.is_running():
            raise RuntimeError("已有命令正在执行中")
        self._callback = callback
        self._encoding = encoding
        self._stream_output = stream_output
        self._stdout_chunks = []
        self._stderr_chunks = []
        self._cancelled = False
        self._timed_out = False
        self._done = False

        if working_dir:
            self._process.setWorkingDirectory(working_dir)
        self._process.start(program, args)
        if close_stdin_with_newline and self._process.waitForStarted(3000):
            self._process.write(b"\r\n")
            self._process.closeWriteChannel()
        if timeout_ms > 0:
            self._timer.start(timeout_ms)

    def cancel(self) -> None:
        if not self.is_running():
            return
        self._cancelled = True
        self._timer.stop()
        self._process.kill()

    def shutdown(self) -> None:
        self._callback = None
        self._timer.stop()
        if self.is_running():
            self._cancelled = True
            self._process.kill()
            self._process.waitForFinished(1500)

    def _on_stdout(self) -> None:
        data = bytes(self._process.readAllStandardOutput())
        if not data:
            return
        self._stdout_chunks.append(data)
        if self._stream_output:
            text = data.decode(self._encoding, errors="replace").rstrip("\r\n")
            if text:
                self.output_line.emit(text, "LOG")

    def _on_stderr(self) -> None:
        data = bytes(self._process.readAllStandardError())
        if not data:
            return
        self._stderr_chunks.append(data)
        if self._stream_output:
            text = data.decode(self._encoding, errors="replace").rstrip("\r\n")
            if text:
                self.output_line.emit(text, "WARNING")

    def _on_timeout(self) -> None:
        if self.is_running():
            self._timed_out = True
            self._process.kill()

    def _on_error(self, error: QProcess.ProcessError) -> None:
        if self._done:
            return
        if error == QProcess.ProcessError.FailedToStart:
            self._timer.stop()
            self._done = True
            cb = self._callback
            self._callback = None
            if cb is not None:
                cb(
                    CommandResult(
                        exit_code=-1,
                        stdout="",
                        stderr=self._process.errorString(),
                        stdout_bytes=b"",
                        stderr_bytes=b"",
                        failed_to_start=True,
                        error_message=self._process.errorString(),
                    )
                )

    def _on_finished(self, exit_code: int, _status: QProcess.ExitStatus) -> None:
        if self._done:
            return
        self._timer.stop()
        self._on_stdout()
        self._on_stderr()
        self._done = True
        out_bytes = b"".join(self._stdout_chunks)
        err_bytes = b"".join(self._stderr_chunks)
        result = CommandResult(
            exit_code=exit_code,
            stdout=out_bytes.decode(self._encoding, errors="replace"),
            stderr=err_bytes.decode(self._encoding, errors="replace"),
            stdout_bytes=out_bytes,
            stderr_bytes=err_bytes,
            cancelled=self._cancelled,
            timed_out=self._timed_out,
        )
        cb = self._callback
        self._callback = None
        if cb is not None:
            cb(result)
