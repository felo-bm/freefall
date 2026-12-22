"""Claude plan provider (fork felo): plans through the user's own Claude Code CLI.

`claudecode:` runs the official, unmodified `claude -p` the user installed and
signed in to, for that same user's own work on this computer. Freefall never
reads, copies or forwards the sign-in. This is for personal use of the fork:
Anthropic does not let a product route its users' requests through their
Claude plans (code.claude.com/docs/en/legal-and-compliance), which is why
upstream asks for an API key. Keep it out of anything given to other people.

The shape of the call follows Open Skydive's provider (MIT,
github.com/Anil-matcha/open-skydive, src/openskydive/providers/claude_code.py).
Two differences:

- A process is started ahead for the next turn and waits on stdin, so a turn
  does not pay for the CLI's start (measured on Windows: 3.5 s to 1.4 s).
- On Windows, where chatgpt.trusted_executable cannot check owners, PATH is
  never searched: only FREEFALL_CLAUDE_BIN or the official install path.

The model gets no tools, no MCP servers, no hooks or settings and an empty
folder. It only writes command lines, which go through the same parser,
safety gate and mode as with any other provider.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec
from .chatgpt import _candidate_dirs, _path_dirs, trusted_executable

DEFAULT_MODEL = "claude-haiku-5-5"
SIGN_IN_HINT = "Run `claude auth login` and sign in with your Claude account."
INSTALL_HINT = (
    "Freefall could not find a trusted Claude Code CLI. Install it (code.claude.com/docs), run "
    "`claude auth login`, or set FREEFALL_CLAUDE_BIN to its absolute path."
)
LOCKDOWN = [
    "--tools",
    "",
    "--strict-mcp-config",
    "--disable-slash-commands",
    "--no-session-persistence",
    "--setting-sources",
    "",
]
TURN_TIMEOUT_S = 90.0
SPARE_MAX_AGE_S = 120.0  # a process nobody used by then is stopped
_LINE_LIMIT = 16 * 1024 * 1024

# What the CLI needs to start, reach the network and find its own sign-in.
# Never an API key: with ANTHROPIC_API_KEY set it would bill the API instead.
_ENV_KEEP = {
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "LANG", "TZ", "TMPDIR",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "CLAUDE_CONFIG_DIR", "__CF_USER_TEXT_ENCODING",
    "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP",
}  # fmt: skip


def find_claude(env: dict[str, str] | None = None, home: Path | None = None) -> str | None:
    env = dict(os.environ) if env is None else env
    home = home or Path.home()
    explicit = (env.get("FREEFALL_CLAUDE_BIN") or "").strip()
    if os.name == "nt":
        p = Path(explicit) if explicit else home / ".local" / "bin" / "claude.exe"
        return str(p) if p.is_absolute() and p.suffix.lower() == ".exe" and p.is_file() else None
    if explicit:
        return trusted_executable(explicit)
    for folder in [*_candidate_dirs(home), *_path_dirs(env)]:
        if found := trusted_executable(Path(folder) / "claude"):
            return found
    return None


def child_env(model: str, env: dict[str, str] | None = None) -> dict[str, str]:
    src = os.environ if env is None else env
    out = {k: v for k, v in src.items() if k in _ENV_KEEP or k.upper() in _ENV_KEEP}
    out["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    if "haiku" in model:
        out["MAX_THINKING_TOKENS"] = "0"  # 2.7 s to 1.4 s; Sonnet 5.5 refuses it
    return out


def build_argv(claude: str, model: str, system: str) -> list[str]:
    argv = [claude, "-p", "--verbose", "--include-partial-messages"]
    argv += ["--input-format", "stream-json", "--output-format", "stream-json", *LOCKDOWN, "--model", model]
    if "haiku" not in model:
        argv += ["--effort", "low"]
    return argv + ["--system-prompt", system]


def user_line(messages: Sequence[Message], images: Sequence[Frame]) -> bytes:
    """One stream-json user message, images first. They go on stdin, never to disk."""
    convo = [m for m in messages if m.role != "system" and m.content]
    text = convo[0].content if len(convo) == 1 else "\n\n".join(f"[{m.role}]\n{m.content}" for m in convo)
    content: list[dict] = [
        {"type": "image", "source": {"type": "base64", "media_type": f.mime, "data": f.b64()}} for f in images
    ]
    content.append({"type": "text", "text": text or "Look at the screen and choose the next commands."})
    return (json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n").encode()


def delta_text(ev: dict) -> str:
    inner = ev.get("event") if ev.get("type") == "stream_event" else None
    delta = inner.get("delta") if isinstance(inner, dict) and inner.get("type") == "content_block_delta" else None
    text = delta.get("text") if isinstance(delta, dict) and delta.get("type") == "text_delta" else ""
    return text if isinstance(text, str) else ""


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    await proc.wait()


class ClaudeCodeProvider:
    supports_images = True
    supports_audio_in = False

    def __init__(self, model: str = "", *, claude: str | None = None, workdir: str | None = None):
        self.model = DEFAULT_MODEL if model in ("", "default") else model
        self.name = f"claudecode:{self.model}"
        self.claude = claude
        self.workdir = workdir
        self.timing = StreamTiming()
        self._spare: tuple[asyncio.subprocess.Process, str, float] | None = None
        self._starting: asyncio.Task | None = None

    async def _start(self, system: str) -> asyncio.subprocess.Process:
        if not self.claude:
            raise ProviderError(INSTALL_HINT)
        if self.workdir:
            Path(self.workdir).mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        return await asyncio.create_subprocess_exec(
            *build_argv(self.claude, self.model, system),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,  # lines that are not JSON are kept for an error
            cwd=self.workdir,
            env=child_env(self.model),
            limit=_LINE_LIMIT,
            **flags,
        )

    async def _prepare(self, system: str) -> None:
        """Leave one process waiting for the next turn. It has only the fixed
        system prompt: nothing about the screen until that turn is sent. It
        ends by itself if this process dies, because its stdin closes."""
        with contextlib.suppress(OSError, ProviderError):
            proc = await self._start(system)
            self._spare = (proc, system, time.monotonic())
            asyncio.get_running_loop().call_later(SPARE_MAX_AGE_S, self._expire, proc)

    def _expire(self, proc: asyncio.subprocess.Process) -> None:
        """The task ended and no turn took it: do not leave it running."""
        if self._spare is not None and self._spare[0] is proc:
            self._spare = None
            with contextlib.suppress(ProcessLookupError):
                proc.kill()

    async def _take(self, system: str) -> asyncio.subprocess.Process:
        if self._starting is not None:
            task, self._starting = self._starting, None
            await task
        spare, self._spare = self._spare, None
        if spare is not None:
            proc, its_system, born = spare
            if proc.returncode is None and its_system == system and time.monotonic() - born < SPARE_MAX_AGE_S:
                return proc
            await _stop(proc)
        return await self._start(system)

    async def aclose(self) -> None:
        if self._starting is not None:
            await asyncio.gather(self._starting, return_exceptions=True)
            self._starting = None
        spare, self._spare = self._spare, None
        if spare is not None:
            await _stop(spare[0])

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
        try:
            proc = await self._take(system)
        except OSError as exc:
            raise ProviderError(f"the Claude Code CLI did not start ({type(exc).__name__})") from exc
        assert proc.stdin and proc.stdout
        streamed, noise = False, ""
        result: dict[str, Any] | None = None
        deadline = asyncio.get_running_loop().time() + TURN_TIMEOUT_S
        try:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):  # it died: its output says why
                proc.stdin.write(user_line(messages, images))
                await proc.stdin.drain()
                proc.stdin.close()
            self.timing.mark_headers()
            self._starting = asyncio.create_task(self._prepare(system))
            while result is None:
                async with asyncio.timeout_at(deadline):  # per read, never around the yields
                    raw = await proc.stdout.readline()
                if not raw:
                    break
                try:
                    ev = json.loads(raw)
                except ValueError:
                    noise = raw.decode(errors="replace").strip() or noise
                    continue
                if not isinstance(ev, dict):
                    continue
                if ev.get("type") == "result":
                    result = ev
                elif chunk := delta_text(ev):
                    streamed = True
                    self.timing.mark_token()
                    yield chunk
            if result is None:
                raise ProviderError(f"the Claude Code CLI stopped mid-turn: {noise[:300] or 'no output'}")
            text = str(result.get("result") or "")
            if result.get("is_error"):
                hint = f" {SIGN_IN_HINT}" if "login" in text.lower() or "auth" in text.lower() else ""
                raise ProviderError(f"Claude Code: {text[:300] or result.get('subtype') or 'error'}{hint}")
            usage = result.get("usage") or {}
            cached = (usage.get("cache_read_input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0)
            self.timing.input_tokens = (usage.get("input_tokens") or 0) + cached
            self.timing.output_tokens = usage.get("output_tokens")
            if not streamed and text:
                self.timing.mark_token()
                yield text
        except TimeoutError as exc:
            raise ProviderError(f"the Claude Code turn took longer than {TURN_TIMEOUT_S:.0f} s") from exc
        finally:
            self.timing.mark_done()
            await _stop(proc)


def create(model: str, config: Any) -> ClaudeCodeProvider:
    data_dir = Path(getattr(config, "data_dir", "") or Path.home() / ".freefall").expanduser()
    return ClaudeCodeProvider(model, claude=find_claude(), workdir=str(data_dir / "claude-workdir"))
