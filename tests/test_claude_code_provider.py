"""The Claude plan provider (fork felo) against a stub CLI: no real `claude`, no network."""

import asyncio
import json
import os
import sys

import pytest

from freefall.config import Config
from freefall.providers import claude_code as cc
from freefall.providers import get_provider
from freefall.providers.base import Frame, Message, ProviderError

STUB = """
import json, os, sys
mode = sys.argv[1]
line = sys.stdin.buffer.readline()
if not line:
    sys.exit(0)
msg = json.loads(line)
open(sys.argv[2], "a").write(json.dumps({"msg": msg, "keys": [k for k in os.environ if "API_KEY" in k]}) + "\\n")
out = lambda o: print(json.dumps(o), flush=True)
def delta(t):
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": t}}})
if mode == "ok":
    delta("click 1 "); delta("2\\n")
    out({"type": "result", "result": "click 1 2", "usage": {"input_tokens": 3, "cache_read_input_tokens": 7, "output_tokens": 5}})
elif mode == "login":
    out({"type": "result", "is_error": True, "result": "Please run /login"})
elif mode == "dies":
    print("boom"); sys.exit(1)
elif mode == "hangs":
    delta("wait 1\\n"); import time; time.sleep(60)
"""
MSGS = [Message("system", "rules"), Message("user", "do it")]


@pytest.fixture
def stub(tmp_path, monkeypatch):
    script, log = tmp_path / "stub.py", tmp_path / "log.jsonl"
    script.write_text(STUB, encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

    def make(mode):
        monkeypatch.setattr(cc, "build_argv", lambda *a: [sys.executable, "-I", str(script), mode, str(log)])
        provider = cc.ClaudeCodeProvider("", claude="unused", workdir=str(tmp_path / "work"))
        provider.calls = lambda: [json.loads(x) for x in log.read_text().splitlines()]
        return provider

    return make


def test_streams_sends_the_image_and_passes_no_key(stub):
    p = stub("ok")

    async def go():
        frame = Frame(seq=1, t=0.0, width=2, height=2, jpeg=b"jpg")
        parts = [x async for x in p.stream(MSGS, images=[frame])]
        await p.aclose()
        return parts

    assert asyncio.run(go()) == ["click 1 ", "2\n"]
    call = p.calls()[0]
    assert [c["type"] for c in call["msg"]["message"]["content"]] == ["image", "text"]
    assert call["msg"]["message"]["content"][1]["text"] == "do it"  # the system prompt goes apart
    assert call["keys"] == []
    assert (p.timing.input_tokens, p.timing.output_tokens) == (10, 5)


def test_the_next_turn_uses_the_waiting_process_only_for_the_same_rules(stub):
    p = stub("ok")

    async def go():
        [x async for x in p.stream(MSGS)]
        await p._starting
        spare = p._spare[0]
        same = await p._take("rules")
        p._spare = (same, "rules", p._spare[2] if p._spare else 1e12)
        other = await p._take("other rules")
        ended = same.returncode is not None
        await cc._stop(other)
        return spare is same, other is not same, ended

    assert asyncio.run(go()) == (True, True, True)


@pytest.mark.parametrize("mode, words", [("login", "claude auth login"), ("dies", "boom")])
def test_errors_say_what_to_do(stub, mode, words):
    p = stub(mode)

    async def go():
        try:
            [x async for x in p.stream(MSGS)]
        finally:
            await p.aclose()

    with pytest.raises(ProviderError, match=words):
        asyncio.run(go())


def test_stopping_a_turn_kills_its_process(stub, monkeypatch):
    p = stub("hangs")
    seen = []
    real = cc._stop

    async def spy(proc):
        await real(proc)
        seen.append(proc.returncode)

    monkeypatch.setattr(cc, "_stop", spy)

    async def go():
        stream = p.stream(MSGS)
        await anext(stream)
        await stream.aclose()
        await p.aclose()

    asyncio.run(asyncio.wait_for(go(), 30))
    assert len(seen) == 2 and None not in seen


def test_no_key_reaches_the_cli_and_no_tools():
    env = cc.child_env("claude-haiku-5-5", {"ANTHROPIC_API_KEY": "x", "ANTHROPIC_BASE_URL": "y", "HOME": "/h"})
    assert not [k for k in env if k.startswith("ANTHROPIC")] and env["HOME"] == "/h"
    argv = cc.build_argv("claude", "m", "s")
    assert argv[argv.index("--tools") + 1] == "" and argv[argv.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in argv


def test_registered_without_a_model():
    assert get_provider("claudecode:", Config()).name == f"claudecode:{cc.DEFAULT_MODEL}"


@pytest.mark.skipif(os.name != "nt", reason="the Windows rule")
def test_windows_never_searches_path(tmp_path):
    (tmp_path / "claude.exe").write_bytes(b"")
    assert cc.find_claude({"PATH": str(tmp_path)}, home=tmp_path) is None
    assert cc.find_claude({"FREEFALL_CLAUDE_BIN": str(tmp_path / "claude.exe")}, home=tmp_path)
    assert cc.find_claude({"FREEFALL_CLAUDE_BIN": "claude.exe"}, home=tmp_path) is None
