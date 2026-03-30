"""StreamingClaudeSession — async generator over Claude CLI stream-json events."""

import asyncio
import json
import os
import signal

from .config import CLAUDE_CMD, HEARTBEAT_INTERVAL, log


class StreamingClaudeSession:
    """Async generator over Claude CLI stream-json events."""

    def __init__(self, prompt: str, session_id: str, initialized: bool = False, cwd: str = "/root"):
        self.prompt = prompt
        self.session_id = session_id
        self.initialized = initialized
        self.cwd = cwd
        self.process = None
        self._stderr_task = None

    async def _drain_stderr(self):
        """Read stderr to prevent buffer deadlock."""
        try:
            async for line in self.process.stderr:
                log.debug("claude stderr: %s", line.decode(errors="replace").strip())
        except Exception:
            pass

    async def events(self):
        """Yield parsed NDJSON events from claude subprocess."""
        cmd = [
            CLAUDE_CMD, "-p", self.prompt,
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--allowedTools", "Bash,Read,Write,Edit,Glob,Grep,WebSearch,WebFetch,NotebookEdit",
        ]
        if self.initialized:
            cmd.extend(["--resume", self.session_id])

        self.process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd,
            start_new_session=True,
        )

        self._stderr_task = asyncio.create_task(self._drain_stderr())

        try:
            while True:
                try:
                    raw_line = await asyncio.wait_for(
                        self.process.stdout.readline(),
                        timeout=HEARTBEAT_INTERVAL,
                    )
                except asyncio.TimeoutError:
                    yield {"type": "_heartbeat"}
                    continue

                if not raw_line:
                    break

                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue

                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue

                yield data

            await self.process.wait()

            if self.process.returncode and self.process.returncode != 0:
                yield {"type": "_error", "message": f"Claude exited with code {self.process.returncode}"}

        finally:
            await self.kill()

    async def kill(self):
        """Kill the subprocess and all children via process group."""
        if self.process and self.process.returncode is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
                # Give it a moment to exit gracefully
                try:
                    await asyncio.wait_for(self.process.wait(), timeout=3)
                except asyncio.TimeoutError:
                    os.killpg(self.process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    self.process.kill()
                except Exception:
                    pass
            try:
                await self.process.wait()
            except Exception:
                pass
        if self._stderr_task and not self._stderr_task.done():
            self._stderr_task.cancel()
