"""StreamingClaudeSession — async generator over Claude CLI stream-json events."""

import asyncio
import json
import os
import signal

from .config import CLAUDE_CMD, HEARTBEAT_INTERVAL, log


class StreamingClaudeSession:
    """Async generator over Claude CLI stream-json events."""

    def __init__(self, prompt: str, session_id: str, initialized: bool = False, cwd: str = "/root", model: str = ""):
        self.prompt = prompt
        self.session_id = session_id
        self.initialized = initialized
        self.cwd = cwd
        self.model = model
        self.process = None
        self._stderr_task = None
        self._completed = False  # True after natural subprocess completion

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
        if self.model:
            cmd.extend(["--model", self.model])
        if self.initialized:
            cmd.extend(["--resume", self.session_id])

        self.process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd,
            start_new_session=True,
            limit=10 * 1024 * 1024,  # 10MB line buffer (Claude can emit large NDJSON lines)
        )

        self._stderr_task = asyncio.create_task(self._drain_stderr())

        try:
            while True:
                # Create readline task once and reuse across heartbeat cycles.
                # Using asyncio.wait instead of asyncio.wait_for avoids cancelling
                # the readline coroutine on timeout, which can corrupt the
                # StreamReader's internal buffer state after repeated cancellations.
                readline_task = asyncio.ensure_future(self.process.stdout.readline())

                while True:
                    done, _ = await asyncio.wait(
                        {readline_task}, timeout=HEARTBEAT_INTERVAL
                    )
                    if done:
                        break
                    yield {"type": "_heartbeat"}

                raw_line = readline_task.result()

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
            self._completed = True

            if self.process.returncode and self.process.returncode != 0:
                yield {"type": "_error", "message": f"Claude exited with code {self.process.returncode}"}

        finally:
            if not self._completed:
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
