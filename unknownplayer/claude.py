"""Claude Code CLI as a model source: one request, no tools, subscription login only."""

import base64
import json
import os
import shutil
from pathlib import Path

MODEL = "claude-opus-5-6"


def executable():
    program = shutil.which("claude")
    if program:
        return program
    # A workbench opened from the desktop may lack the shell's PATH.
    name = "claude.exe" if os.name == "nt" else "claude"
    path = Path.home() / ".local" / "bin" / name
    return str(path) if path.is_file() else None


def signed_in(output):
    """Only a claude.ai subscription counts; an API key would bill per use."""
    try:
        status = json.loads(output[output.index("{") : output.rindex("}") + 1])
    except ValueError:
        return False
    return bool(status.get("loggedIn")) and status.get("authMethod") == "claude.ai"


def request(program, guard, prompt, shape, images):
    cmd = [
        program,
        "-p",
        "--safe-mode",
        "--tools",
        "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--system-prompt",
        guard,
        "--model",
        os.getenv("UP_CLAUDE_MODEL") or MODEL,
        "--effort",
        "low",
        "--verbose",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--json-schema",
        json.dumps(shape, ensure_ascii=False),
    ]
    content = [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": base64.b64encode(Path(p).read_bytes()).decode(),
            },
        }
        for p in images
    ] + [{"type": "text", "text": prompt}]
    message = {"type": "user", "message": {"role": "user", "content": content}}
    return cmd, (json.dumps(message, ensure_ascii=False) + "\n").encode("utf8")


def response(output):
    """Return (answer, model, usd, error). The final result line carries all of them."""
    result = {}
    for line in output.splitlines():
        if '"type":"result"' not in line.replace(" ", ""):
            continue
        try:
            result = json.loads(line)
        except ValueError:
            continue
    usd = result.get("total_cost_usd") or 0
    model = next(iter(result.get("modelUsage") or {}), "")
    if not result or result.get("is_error") or result.get("subtype") != "success":
        return None, model, usd, str(result.get("result") or output[-2000:])
    answer = result.get("structured_output")
    if answer is None:
        text = result.get("result") or ""
        try:
            answer = json.loads(text[text.index("{") : text.rindex("}") + 1])
        except ValueError:
            pass
    return answer, model, usd, ""
