"""Talks to Claude through the Claude Code login on this computer."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

MODEL = os.environ.get("JOBFINDER_MODEL", "sonnet")
LIGHT = os.environ.get("JOBFINDER_LIGHT_MODEL", "haiku")  # simple sorting and reading: far cheaper
spent = {"cost": 0.0, "calls": 0}


class ClaudeError(Exception):
    """gone=True: no use asking again soon (out of usage, signed out or not installed)."""
    def __init__(self, text="", gone=False):
        super().__init__(text)
        self.gone = gone


_gone = {"until": 0, "why": ""}  # after such an answer, everything uses its backup at once instead of waiting


def is_gone():
    return time.time() < _gone["until"]


def retry():
    """She started something new: ask Claude again."""
    _gone["until"] = 0


def find_exe():
    # Claude Code updates itself now and then, and is gone for a few seconds while it does.
    for wait in (0, 3, 5, 10, 15):
        time.sleep(wait)
        found = shutil.which("claude")
        if not found:
            continue
        # The .cmd wrapper goes through cmd.exe, which mangles quotes. Use the real program.
        real = Path(found).parent / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"
        if real.exists():
            return str(real)
        if not real.parent.parent.exists():
            return found  # installed some other way
    raise ClaudeError("Claude Code is not installed.", gone=True)


def _workdir():
    work = Path(tempfile.gettempdir()) / "job-finder-empty"
    work.mkdir(exist_ok=True)
    return work


def usage():
    """What is left of the Claude plan. This command is free: it never reaches the model."""
    try:
        p = subprocess.run([find_exe(), "-p", "--output-format", "json", "--no-session-persistence", "--strict-mcp-config",
                            "--setting-sources", "", "--tools", ""], input="/usage", capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=40, cwd=_workdir(), env=_env(),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return parse_usage(json.loads(p.stdout).get("result") or "")
    except (subprocess.SubprocessError, OSError, ValueError, AttributeError, ClaudeError):
        return []


def parse_usage(text):
    out = []
    for kind, name in (("session", "Right now"), ("week (all models)", "This week")):
        m = re.search(rf"Current {re.escape(kind)}: (\d+)% used(.*)", text)
        if m:
            back = re.search(r"resets (.+?)(?: \(|$)", m.group(2))
            out.append({"name": name, "left": max(0, 100 - int(m.group(1))), "resets": back and back.group(1)})
    return out


def _env():
    # Drop outer-session settings, and any API key so the plan login is used.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC_"))}
    for k in ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_GIT_BASH_PATH"):
        if k in os.environ:
            env[k] = os.environ[k]
    return env


def _run(prompt, system, schema, tools="", timeout=240, effort="low", model=None):
    cmd = [find_exe(), "-p", "--model", model or MODEL, *([] if model == LIGHT else ["--effort", effort]), "--output-format", "stream-json",
           "--verbose", "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "",
           "--permission-mode", "dontAsk", "--tools", tools, "--system-prompt", system,
           "--json-schema", json.dumps(schema)]
    if tools:
        cmd += ["--allowedTools", tools]
    try:
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, cwd=_workdir(), env=_env(),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        raise ClaudeError("Claude Code is updating. Try again in a minute.")
    except subprocess.TimeoutExpired:
        raise ClaudeError("Claude took too long.")
    result = None
    for line in p.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            result = event
            spent["cost"] += event.get("total_cost_usd") or 0
            spent["calls"] += 1
    if not result or result.get("is_error") or result.get("structured_output") is None:
        text = str((result or {}).get("result") or p.stderr or "no answer").strip()
        low, gone = text.lower(), True
        if "limit" in low or "out of" in low or "credit balance" in low:
            text = "Claude plan limit reached. Try again later."
        elif "login" in low or "log in" in low or "authenticat" in low:
            text = "Claude is signed out. Open a terminal, type claude, and sign in."
        else:
            gone = False
        raise ClaudeError(text[:200], gone)
    return result["structured_output"], p.stdout


def _try(*args):
    if is_gone():
        raise ClaudeError(_gone["why"], gone=True)
    try:
        return _run(*args)
    except ClaudeError as e:
        if e.gone:
            _gone.update(until=time.time() + 300, why=str(e))
        raise


def ask(prompt, system, schema, timeout=240, effort="low", model=None):
    """One answer, no tools: job text from the web can't make Claude do anything."""
    return _try(prompt, system, schema, "", timeout, effort, model)[0]


def ask_web(prompt, system, schema, timeout=300):
    """Answer using web search only. Also returns the raw log, to check links are real."""
    return _try(prompt, system, schema, "WebSearch", timeout)
