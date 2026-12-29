"""Run finite native commands without buffering unbounded subprocess output."""

import os
import resource
import selectors
import subprocess
import time


class OutputLimitExceeded(ValueError):
    def __init__(self, stream: str, limit: int) -> None:
        super().__init__(f"command {stream} exceeded its byte limit")
        self.stream = stream
        self.limit = limit


def run_bounded(
    command: list[str], *, timeout: float, max_stdout_bytes: int,
    max_stderr_bytes: int = 0, input: bytes | None = None,
    file_size_limit: int | None = None,
) -> subprocess.CompletedProcess[bytes]:
    if timeout <= 0 or max_stdout_bytes < 0 or max_stderr_bytes < 0:
        raise ValueError("command timeout and output limits are invalid")
    if file_size_limit is not None and file_size_limit < 0:
        raise ValueError("command file-size limit is invalid")
    # Only the single-threaded mirror's SCP child needs a file-size limit.
    limit_file = None
    if file_size_limit is not None:
        def limit_file() -> None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (file_size_limit, file_size_limit))

    process = subprocess.Popen(
        command, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE if max_stdout_bytes else subprocess.DEVNULL,
        stderr=subprocess.PIPE if max_stderr_bytes else subprocess.DEVNULL,
        preexec_fn=limit_file,
    )
    deadline = time.monotonic() + timeout
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    limits = {"stdout": max_stdout_bytes, "stderr": max_stderr_bytes}
    offset = 0
    try:
        with selectors.DefaultSelector() as selector:
            for name in ("stdout", "stderr"):
                stream = getattr(process, name)
                if stream is not None:
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)
            if process.stdin is not None:
                if input:
                    os.set_blocking(process.stdin.fileno(), False)
                    selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
                else:
                    process.stdin.close()
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                events = selector.select(remaining)
                if not events:
                    raise subprocess.TimeoutExpired(command, timeout)
                for key, _ in events:
                    if key.data == "stdin":
                        written = os.write(key.fd, input[offset:offset + 65536])
                        offset += written
                        if offset == len(input):
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                        continue
                    block = os.read(key.fd, 65536)
                    if not block:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                    else:
                        buffer = buffers[key.data]
                        if len(buffer) + len(block) > limits[key.data]:
                            raise OutputLimitExceeded(key.data, limits[key.data])
                        buffer.extend(block)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, timeout)
        code = process.wait(timeout=remaining)
        return subprocess.CompletedProcess(
            command, code, bytes(buffers["stdout"]), bytes(buffers["stderr"]))
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()
