"""Running a shell command in the cloud computer, with two limits that hold:
time (the command and everything it started are stopped) and memory (output is
read as it comes; only its start and end are kept)."""

import asyncio
import os
import signal


class Clip:
    """The start and the end of a command's output, however much there is in
    between: the middle is thrown away as it arrives, so a command that prints
    gigabytes costs a few kilobytes here instead of the container's memory."""

    def __init__(self, limit: int):
        self.half = limit // 2
        self.head = b""
        self.tail = b""
        self.total = 0

    def add(self, data: bytes) -> None:
        self.total += len(data)
        room = self.half - len(self.head)
        if room > 0:
            self.head, data = self.head + data[:room], data[room:]
        if data:
            self.tail = (self.tail + data)[-self.half:]

    def text(self) -> str:
        cut = self.total - len(self.head) - len(self.tail)
        middle = b"\n[... %d bytes of output cut ...]\n" % cut if cut else b""
        return (self.head + middle + self.tail).decode("utf-8", errors="replace")


async def run_shell(command: str, timeout: float, limit: int, cwd: str) -> dict:
    proc = await asyncio.create_subprocess_exec(
        "bash", "-lc", command,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, cwd=cwd,
        start_new_session=True,  # its own process group, so a timeout can stop all of it
    )
    clip = Clip(limit)

    async def finish():
        while chunk := await proc.stdout.read(65536):
            clip.add(chunk)
        await proc.wait()

    try:
        await asyncio.wait_for(finish(), timeout)
    except TimeoutError:
        return {"exit_code": None, "output": f"Stopped after {timeout:g}s without finishing.\n{clip.text()}".rstrip()}
    finally:
        # On a timeout, and when the request itself is dropped: the whole group, not
        # only bash. Whatever it started (a server, a download) would otherwise run
        # on, holding memory until the computer is reset.
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()
    return {"exit_code": proc.returncode, "output": clip.text()}
