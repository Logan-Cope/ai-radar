"""Calls your own Claude Code, locked down: no shell, no web, no settings, hooks, plugins or connectors of yours."""

import atexit
import contextlib
import json
import os
import shutil
import signal
import subprocess
import threading


class ClaudeError(Exception):
    pass


running = set()  # Claude Code runs under way: they end with Radar
stopping = threading.Event()  # Radar is stopping: no run starts after this
starting = (
    threading.RLock()
)  # a run starts, or Radar stops, never both at once; a signal can land while its own thread holds it
CLOSED = "Radar was closed before this finished"


def stop(p):
    """Claude Code and everything it started. On a Mac and Linux it leads a process group of its own, so its commands
    go too."""
    if not p.pid or p.pid < 0:  # killpg(0) would be Radar's own group
        return
    try:
        if os.name == "nt":
            p.kill()
        else:
            os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass


@atexit.register
def stop_all():
    """Radar is stopping: end every run under way, and start no more."""
    with starting:
        stopping.set()
        under_way = list(running)
    for p in under_way:
        stop(p)


def env():
    """This computer's environment without what Claude Code sets in the programs it starts, so a Radar it started makes the same calls."""
    return {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}


# what a fenced run's Claude Code starts with: enough to run, sign in and connect, and nothing else of yours
KEEP = (
    *("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "TMPDIR"),
    *("CLAUDE_CONFIG_DIR", "ANTHROPIC_BASE_URL", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"),
    *("NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE"),
)
# for Claude Code, never its commands
SIGN_IN = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")


def sealed(tmp):
    """The environment for a run where a stranger's commands run. Claude Code's own variables and everything else you
    set are left out; the sign-in ones stay for Claude Code, and the sandbox keeps them from its commands. Claude Code's
    temp files go in `tmp`, one of the folders its commands can read."""
    keep = {k: v for k, v in os.environ.items() if k in KEEP + SIGN_IN or k.startswith("LC_")}
    return {**keep, "CLAUDE_CODE_TMPDIR": str(tmp)}


def exe():
    places = (
        (r"~\.local\bin\claude.exe", r"%APPDATA%\npm\claude.cmd")  # its installer, and npm
        if os.name == "nt"
        else ("~/.local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude")
    )
    found = shutil.which("claude") or next(
        (p for p in map(os.path.expanduser, map(os.path.expandvars, places)) if os.path.exists(p)), None
    )
    if not found:
        raise ClaudeError(
            "Claude Code isn't installed. Get it at claude.com/claude-code, then run claude once to sign in."
        )
    return found


def run(
    prompt,
    cwd,
    model="sonnet",
    tools="",
    schema=None,
    budget=1.0,
    timeout=600,
    sandbox=None,
    tmp=None,
    agents=None,
    log=None,
):
    """`sandbox`: settings that fence the run in. Its commands then run without asking, inside the fence, and Claude Code
    gets only sealed(tmp), with `tmp` as its temp folder. `agents`: helper agents, as Claude Code takes them. `log`: a
    file for the whole conversation."""
    args = [
        exe(),
        "-p",
        "--restricted",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--model",
        model,
        "--tools",
        tools,
        "--output-format",
        "json",
        "--max-budget-usd",
        str(budget),
    ]
    if tools:
        args += ["--permission-mode", "acceptEdits"]
    if schema:
        args += ["--json-schema", json.dumps(schema)]
    if sandbox:
        args += ["--settings", json.dumps(sandbox), "--allowedTools", "Bash"]
    if agents:
        args += ["--agents", json.dumps(agents)]
    if log:
        args += ["--verbose"]  # every message, not only the last
    with starting:
        if stopping.is_set():
            raise ClaudeError(CLOSED)
        p = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            cwd=str(cwd),
            env=sealed(tmp) if sandbox else env(),
            start_new_session=os.name != "nt",
        )
        running.add(p)
    with p:
        try:
            out, err = p.communicate(prompt, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ClaudeError(f"Claude took longer than {timeout // 60} minutes") from None
        finally:  # after every run, however it ended: a command it left running goes with it
            stop(p)
            running.discard(p)
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(5)  # Ctrl+C would leave it unreaped
    if stopping.is_set():
        raise ClaudeError(CLOSED)
    if log:
        with open(log, "w", encoding="utf-8") as f:
            f.write(out)
    try:
        d = json.loads(out)
        d = next(x for x in reversed(d) if x.get("type") == "result") if isinstance(d, list) else d
    except (ValueError, StopIteration):
        if "unknown option" in err:
            raise ClaudeError("Your Claude Code is too old for this. Run: claude update") from None
        raise ClaudeError((err or out or "Claude gave no answer").strip()[-300:]) from None
    if d.get("is_error") and "not logged in" in str(d.get("result")).lower():
        raise ClaudeError("Claude Code isn't signed in. Run claude in a terminal, sign in, then try again.")
    if d.get("is_error"):
        raise ClaudeError(str(d.get("result") or d.get("subtype") or "Claude stopped with an error")[:300])
    return {
        "text": d.get("result") or "",
        "data": d.get("structured_output"),
        "cost": d.get("total_cost_usd") or 0,
        "seconds": round((d.get("duration_ms") or 0) / 1000),
    }
