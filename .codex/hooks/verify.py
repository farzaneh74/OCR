"""Query the installed Codex app server without opening a thread or approving hooks."""
import json
from pathlib import Path
import subprocess
import threading

root = Path(__file__).resolve().parents[2]
source = root / ".codex/hooks.json"
expected = json.loads(source.read_text("utf-8"))["hooks"]
p = subprocess.Popen(["codex", "app-server"], cwd=root, stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
timer = threading.Timer(15, p.kill)
timer.start()


def request(i, method, params):
    print(json.dumps(dict(id=i, method=method, params=params)), file=p.stdin, flush=True)
    for line in p.stdout:
        reply = json.loads(line)
        if reply.get("id") == i:
            return reply["result"]
    raise SystemExit("No app-server reply. Check Codex version and PATH.")


try:
    request(1, "initialize", {"clientInfo": {"name": "memory_check", "version": "1"},
                              "capabilities": {"experimentalApi": True}})
    result = request(2, "hooks/list", {"cwds": [str(root)]})
    found = set()
    for entry in result["data"]:
        for hook in entry["hooks"]:
            if Path(hook.get("sourcePath") or "") == source:
                event = hook["eventName"]
                found.add(event.lower())
                print(event, "enabled:", hook["enabled"], "trust:", hook["trustStatus"])
    if found != {name.lower() for name in expected}:
        raise SystemExit("Expected project hooks missing. Check workspace trust.")
finally:
    timer.cancel()
    p.terminate()
    p.wait()
