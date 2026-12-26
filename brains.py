"""Run the chat on your own Claude or ChatGPT plan, through the official Claude Code and Codex apps on this Mac."""
import json
import os
import queue
import secrets
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

import keys
from paths import DATA

# id, name in Settings, which app runs it, model
BRAINS = (("openrouter", "OpenRouter: Claude Haiku", None, None),
          ("claude-sonnet", "Claude plan: Sonnet", "claude", "sonnet"),
          ("claude-haiku", "Claude plan: Haiku", "claude", "haiku"),
          ("codex-luna", "ChatGPT plan: GPT-6 Luna", "codex", "gpt-6-luna"))
PLANS = {"claude": {"name": "Claude plan", "app": "Claude Code", "login": ["auth", "login"], "status": ["auth", "status", "--json"],
                    "install": "https://code.claude.com/docs/en/setup"},
         "codex": {"name": "ChatGPT plan", "app": "Codex", "login": ["login"], "status": ["login", "status"],
                   "install": "https://learn.chatgpt.com/docs/codex/cli"}}
PLACES = [os.path.expanduser(p) for p in ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.npm-global/bin", "~/.bun/bin")]
QUIET_SECS = 30  # no sign of life for this long means something is wrong
CODEX_OFF = ("shell_tool", "unified_exec", "computer_use", "browser_use", "browser_use_external", "in_app_browser", "apps", "plugins",
             "remote_plugin", "multi_agent", "memories", "image_generation", "view_image", "hooks", "goals", "sleep_tool", "tool_suggest")
TOKEN = secrets.token_hex(24)


LLM_URL = "https://openrouter.ai/api/v1/chat/completions"
LLM_MODEL = "anthropic/claude-haiku-4.5"  # on OpenRouter, for quick questions and as the backup brain


def quick_llm(system, text, most, wait=30, **extra):
    """One question to OpenRouter, up to this many tokens back. Returns (reply, ms, cost in dollars or None)."""
    t = time.time()
    r = requests.post(LLM_URL, headers={"Authorization": f"Bearer {keys.OPENROUTER}"}, timeout=wait,
                      json={"model": LLM_MODEL, "max_tokens": most, "usage": {"include": True}, **extra,
                            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]})
    r.raise_for_status()
    j = r.json()
    return (j["choices"][0]["message"]["content"] or "").strip(), int((time.time() - t) * 1000), (j.get("usage") or {}).get("cost")


class BrainError(Exception):
    pass


# --------------------------------------------------------------------------- Finding and signing in
def search_path():
    return os.pathsep.join([*PLACES, os.environ.get("PATH", "/usr/bin:/bin")])  # apps opened from Finder get a very short PATH


def find(kind):
    return shutil.which(kind, path=search_path())


def child_env():
    skip = ("CLAUDECODE", "CLAUDE_CODE_", "ANTHROPIC_", "OPENAI_API_KEY", "CODEX_API_KEY")  # a stray API key would be billed instead of the plan
    return {**{k: v for k, v in os.environ.items() if not k.startswith(skip)}, "PATH": search_path(), "CORE_TOOL_TOKEN": TOKEN}


def plan_status(kind):
    """'missing' (app not installed), 'out' (not signed in to a plan) or 'in'."""
    path = find(kind)
    if not path:
        return "missing"
    try:
        r = subprocess.run([path, *PLANS[kind]["status"]], capture_output=True, text=True, timeout=20, env=child_env())
    except Exception as exc:
        print(f"  {kind} status failed: {exc}")
        return "out"
    if kind == "claude":
        try:
            info = json.loads(r.stdout)
        except ValueError:
            return "out"
        return "in" if info.get("loggedIn") and info.get("subscriptionType") else "out"
    return "in" if "using chatgpt" in (r.stdout + r.stderr).lower() else "out"


def connect(kind):
    """Open the app's own sign in, or its install page. The login never passes through Core."""
    path = find(kind)
    if not path:
        subprocess.run(["open", PLANS[kind]["install"]])
        return "missing"
    os.makedirs(DATA, exist_ok=True)
    script = os.path.join(DATA, f"connect-{kind}.command")
    with open(script, "w", encoding="utf-8") as f:
        f.write(f'#!/bin/zsh\nclear\necho "Signing in to {PLANS[kind]["app"]}. Finish in your browser."\n'
                f'"{path}" {" ".join(PLANS[kind]["login"])}\necho\necho "You can close this window and go back to Core."\n')
    os.chmod(script, 0o700)
    subprocess.run(["open", script], check=True)
    return "opened"


# --------------------------------------------------------------------------- Core's tools, offered to either app over a local MCP server
class ToolServer:
    def __init__(self, tools, use_tool):
        self.tools = [{"name": t["function"]["name"], "description": t["function"]["description"],
                       "inputSchema": t["function"]["parameters"]} for t in tools]
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":  # nothing else on this Mac gets to run commands
                    return self.reply(401)
                try:
                    message = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                except ValueError:
                    return self.reply(400)
                if not isinstance(message, dict) or "id" not in message:
                    return self.reply(202)
                self.reply(200, {"jsonrpc": "2.0", "id": message["id"], **outer.answer(message, use_tool)})

            def do_GET(self):
                self.reply(405)

            do_DELETE = do_GET

            def reply(self, code, body=None):
                data = json.dumps(body).encode() if body else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/mcp"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def answer(self, message, use_tool):
        method, params = message.get("method"), message.get("params") or {}
        if method == "initialize":
            return {"result": {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                               "serverInfo": {"name": "core", "version": "1"}}}
        if method == "tools/list":
            return {"result": {"tools": self.tools}}
        if method == "tools/call":
            text = use_tool(params.get("name"), params.get("arguments") or {})
            return {"result": {"content": [{"type": "text", "text": text}]}}
        if method == "ping":
            return {"result": {}}
        return {"error": {"code": -32601, "message": "Not supported"}}

    def close(self):
        self.http.shutdown()
        self.http.server_close()


# --------------------------------------------------------------------------- The two apps, kept running for the whole chat
class PlanBrain:
    """ask() speaks the reply through say() as it's written, and returns the whole text."""

    def __init__(self, model, system, tools, use_tool):
        self.model, self.system = model, system
        self.path = find(self.kind)
        if not self.path:
            raise BrainError(f"{PLANS[self.kind]['app']} isn't installed")
        self.lock, self.lines, self.closed = threading.Lock(), queue.Queue(), False
        self.on_draft = lambda name, raw: None  # called with a tool's name and its arguments so far, while they're still being written
        self.stopped = lambda: False  # whether the reply being written has been called off
        self.server = ToolServer(tools, use_tool)
        work = os.path.join(DATA, "empty")  # an empty folder, so there are no project files to pick up
        os.makedirs(work, exist_ok=True)
        self.work = work
        try:
            self.process = subprocess.Popen([self.path, *self.arguments()], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=child_env(), cwd=work)
        except OSError as exc:
            self.server.close()
            raise BrainError(str(exc))
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            try:
                self.lines.put(json.loads(line))
            except ValueError:
                pass
        self.lines.put(None)

    def _write(self, message):
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise BrainError(f"{PLANS[self.kind]['app']} stopped")

    def _next(self, timeout):
        """The next message, or None if nothing came in time."""
        try:
            message = self.lines.get(timeout=timeout)
        except queue.Empty:
            return None
        if message is None:
            self.lines.put(None)
            raise BrainError(f"{PLANS[self.kind]['app']} stopped")
        return message

    def ask(self, text, say, cancelled):
        with self.lock:  # one reply at a time, a new one waits for the old one to wind down
            if cancelled.is_set():
                return ""
            self.stopped = cancelled.is_set
            self.begin(text)
            reply, quiet = "", time.time()
            while True:
                message = self._next(0.05)
                if cancelled.is_set():
                    self._wind_down()
                    return reply
                if message is None:
                    if time.time() - quiet > QUIET_SECS:
                        self.close()
                        raise BrainError(f"{PLANS[self.kind]['app']} went quiet")
                    continue
                quiet = time.time()
                piece, done = self.understand(message)
                if piece:
                    reply += piece
                    say(piece)
                if done:
                    return reply

    def _wind_down(self):
        self.interrupt()
        deadline = time.time() + 6
        while time.time() < deadline:
            message = self._next(0.1)
            if message:
                try:
                    if self.understand(message)[1]:
                        return
                except BrainError:
                    return  # being stopped is reported as an error, that's fine here
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.server.close()
        try:
            self.process.stdin.close()
            self.process.wait(1.5)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()


class ClaudeBrain(PlanBrain):
    kind = "claude"

    def arguments(self):
        servers = {"mcpServers": {"core": {"type": "http", "url": self.server.url, "headers": {"Authorization": "Bearer ${CORE_TOOL_TOKEN}"}}}}
        return ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--include-partial-messages", "--verbose",
                "--tools", "", "--setting-sources", "", "--strict-mcp-config", "--mcp-config", json.dumps(servers),
                "--allowedTools", ",".join(f"mcp__core__{t['name']}" for t in self.server.tools), "--permission-mode", "dontAsk",
                "--no-session-persistence", "--system-prompt", self.system, "--model", self.model]

    def begin(self, text):
        self._write({"type": "user", "message": {"role": "user", "content": text}})

    def interrupt(self):
        self._write({"type": "control_request", "request_id": secrets.token_hex(6), "request": {"subtype": "interrupt"}})

    def understand(self, message):
        if message.get("type") == "stream_event":
            event = message["event"]
            if event["type"] == "message_start":
                self.drafting, self.tool_count = None, 0
            elif event["type"] == "content_block_start":
                tool = event["content_block"]["type"] == "tool_use"
                self.tool_count = getattr(self, "tool_count", 0) + tool
                # only the first one, since a later one has to wait for those before it
                self.drafting = [event["content_block"]["name"].removeprefix("mcp__core__"), ""] if tool and self.tool_count == 1 else None
            elif getattr(self, "drafting", None) and (event.get("delta") or {}).get("type") == "input_json_delta":
                self.drafting[1] += event["delta"]["partial_json"]
                self.on_draft(*self.drafting)
            if event["type"] == "content_block_start" and event["content_block"]["type"] == "text":
                return " ", False  # keeps the words before and after a command apart
            delta = event.get("delta") or {}
            return (delta["text"], False) if delta.get("type") == "text_delta" else ("", False)
        if message.get("type") == "result":
            if message.get("is_error"):
                raise BrainError(str(message.get("result") or message.get("errors") or "Claude Code couldn't answer")[:200])
            return "", True
        return "", False


class CodexBrain(PlanBrain):
    kind = "codex"

    def arguments(self):
        self.count, self.thread, self.turn = 0, None, None
        off = [part for name in CODEX_OFF for part in ("--disable", name)]
        try:  # your own Codex tool servers stay out of Core, and if they can't be listed it doesn't start
            listed = subprocess.run([self.path, *off, "mcp", "list", "--json"], capture_output=True, text=True, timeout=15, env=child_env())
            others = [s["name"] for s in json.loads(listed.stdout) if s["name"] != "core"]
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            self.server.close()
            raise BrainError(f"Couldn't check Codex's own tools: {exc}")
        off += [part for name in others for part in ("-c", f"mcp_servers.{name}.enabled=false")]
        return [*off, "app-server", "--listen", "stdio://"]

    def _call(self, method, params):
        self.count += 1
        self._write({"id": self.count, "method": method, "params": params})
        return self.count

    def _result(self, number):
        deadline = time.time() + 20
        while time.time() < deadline:
            message = self._next(0.5)
            if message and message.get("id") == number and "method" not in message:
                if message.get("error"):
                    raise BrainError(str(message["error"].get("message", "Codex said no"))[:200])
                return message["result"]
        raise BrainError("Codex didn't start")

    def begin(self, text):
        if not self.thread:
            self._result(self._call("initialize", {"clientInfo": {"name": "core", "title": "Core", "version": "1"}}))
            self._write({"method": "initialized"})
            tools = {"url": self.server.url, "bearer_token_env_var": "CORE_TOOL_TOKEN", "default_tools_approval_mode": "approve"}
            started = self._result(self._call("thread/start", {
                "model": self.model, "cwd": self.work, "sandbox": "read-only", "approvalPolicy": "never", "ephemeral": True,
                "baseInstructions": self.system, "config": {"web_search": "disabled", "mcp_servers": {"core": tools}}}))
            self.thread = started["thread"]["id"]
        self.turn = None
        self.turn = self._result(self._call("turn/start", {"threadId": self.thread, "input": [{"type": "text", "text": text}],
                                                           "effort": "low"}))["turn"]["id"]

    def interrupt(self):
        self._call("turn/interrupt", {"threadId": self.thread, "turnId": self.turn})

    def understand(self, message):
        method, params = message.get("method"), message.get("params") or {}
        if method and "id" in message:
            self._refuse(message, method, params)
        elif method == "item/started":
            item = params.get("item") or {}
            if item.get("type") in ("commandExecution", "fileChange") or item.get("type") == "mcpToolCall" and item.get("server") != "core":
                self.close()  # should be impossible with everything switched off, so stop rather than carry on
                raise BrainError(f"Codex tried to use something other than Core's tools ({item.get('server') or item['type']})")
            return (" ", False) if item.get("type") == "agentMessage" else ("", False)
        elif method == "item/agentMessage/delta":
            return params.get("delta", ""), False
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            if turn.get("status") == "failed":
                raise BrainError(str((turn.get("error") or {}).get("message", "Codex couldn't answer"))[:200])
            return "", turn.get("id") in (None, self.turn)
        return "", False

    def _refuse(self, message, method, params):
        """Codex asks before it does things. Only Core's own tools get a yes."""
        if method == "mcpServer/elicitation/request":
            ours = params.get("serverName") == "core"
            self._write({"id": message["id"], "result": {"action": "accept" if ours else "decline", "content": {} if ours else None}})
        elif method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            self._write({"id": message["id"], "result": {"decision": "decline"}})
        else:
            self._write({"id": message["id"], "error": {"code": -32601, "message": "Not allowed in Core"}})


def make_brain(brain_id, system, tools, use_tool):
    """None means OpenRouter."""
    kind, model = next(((k, m) for i, _, k, m in BRAINS if i == brain_id), (None, None))
    return {"claude": ClaudeBrain, "codex": CodexBrain}[kind](model, system, tools, use_tool) if kind else None
