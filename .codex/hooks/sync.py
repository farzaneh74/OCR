"""Synchronize reviewed Markdown through an isolated bare Git repository."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory as m

REF = "refs/heads/ocr-memory"
CACHE = m.LOCAL / "isolated.git"
BASE = m.LOCAL / "base.json"
STATUS = m.LOCAL / "sync-status.txt"
URL = re.compile(r"(?:https://github\.com/|git@github\.com:)farzaneh74/OCR(?:\.git)?", re.I)


def remote():
    for name in m.git("remote").splitlines():
        url = m.git("remote", "get-url", name)
        if URL.fullmatch(url):
            return url
    raise ValueError("Expected GitHub remote missing")


def run(*args, data=None, bare=True, timeout=15):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never",
               GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=yes")
    cmd = ["git", "-c", "core.hooksPath=" + os.devnull]
    if bare:
        cmd += ["--git-dir", str(m.guard(CACHE))]
    out = subprocess.run(cmd + list(args), input=data.encode() if data is not None else None,
                         cwd=m.ROOT, capture_output=True, check=True, timeout=timeout, env=env).stdout.decode()
    return out if args[0] == "cat-file" and args[1] == "blob" else out.strip()


def allowed(name):
    return name in [d + ".md" for d in m.DOCS] or bool(re.fullmatch(
        r"(?:inbox|summaries)/[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}\.md", name))


def validated(text):
    if not text.strip() or len(text.encode()) > 32000 or m.SENSITIVE.search(text):
        raise ValueError("Unsafe, empty or oversized note")
    return text


def local():
    paths = [m.MEM / (d + ".md") for d in m.DOCS]
    for folder in ("inbox", "summaries"):
        paths.extend(m.guard(m.MEM / folder).glob("*.md"))
    result = {}
    for p in paths:
        name = p.relative_to(m.MEM).as_posix()
        if allowed(name) and m.guard(p).is_file():
            result[name] = validated(m.read(p))
    return result


def compare(base, here, there):
    diff = {}
    for name in sorted(set(here) | set(there) | set(base)):
        a, b = here.get(name), there.get(name)
        if a == b:
            continue
        if a is None:
            action = "remote-only" if name not in base else "missing-local"
        elif b is None:
            action = "local-only" if name not in base else "missing-remote"
        elif base.get(name) == m.digest(a):
            action = "remote-changed"
        elif base.get(name) == m.digest(b):
            action = "local-changed"
        else:
            action = "conflict"
        diff[name] = action
    return diff


def snapshot(rev):
    if not rev:
        return {}
    result = {}
    for row in run("ls-tree", "-r", rev).splitlines():
        info, path = row.split("\t", 1)
        if not info.startswith("100644 blob ") or not path.startswith("memory/") or not allowed(path[7:]):
            raise ValueError("Unexpected branch contents")
        oid = info.split()[-1]
        if int(run("cat-file", "-s", oid)) > 32000:
            raise ValueError("Large note")
        result[path[7:]] = validated(run("cat-file", "blob", oid).replace("\r\n", "\n"))
    return result


def sync(action, names, url):
    base = json.loads(m.read(BASE, "{}"))
    here = local() if action != "check" else {}
    previous = m.read(m.LOCAL / "revision")
    if action == "dry-run":
        rev = previous
        there = snapshot(rev)
    else:
        response = run("ls-remote", "--heads", url, REF, bare=False, timeout=2 if action == "check" else 15)
        rev = response.split()[0] if response else ""
        if action == "check":
            status = "remote branch absent" if not rev else (
                "remote matches cache" if rev == m.read(m.LOCAL / "revision") else "remote changed; review with fetch")
            return status
        if not rev and m.read(m.LOCAL / "revision"):
            raise ValueError("Remote branch missing")
        if action in ("import", "publish") and rev != previous:
            raise ValueError("Fetch and review the new remote revision first")
        if not m.guard(CACHE).exists():
            run("init", "--bare", str(CACHE), bare=False)
        if rev:
            run("fetch", "--no-tags", url, REF)
            if run("rev-parse", "FETCH_HEAD") != rev:
                raise ValueError("Remote moved")
            run("update-ref", "refs/memory/preview", rev)
        there = snapshot(rev)
        for name, body in there.items():
            m.write(m.LOCAL / "preview" / name, body)
        m.write(m.LOCAL / "revision", rev)
    diff = compare(base, here, there)
    for name, state in diff.items():
        print(state, name)
    if action == "import":
        for name in names:
            if diff.get(name) != "remote-only":
                raise ValueError("Only new remote notes can be imported")
            path = m.guard(m.MEM / name)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8", newline="\n") as f:
                f.write(there[name])
            here[name] = there[name]
    if action == "publish":
        if any(diff.get(name) not in ("local-only", "local-changed") for name in names):
            raise ValueError("Resolve conflicts before publishing")
        run("read-tree", rev or "--empty")
        for name in names:
            body = here[name]
            oid = run("hash-object", "-w", "--stdin", data=body)
            run("update-index", "--add", "--cacheinfo", "100644", oid, "memory/" + name)
            there[name] = body
        tree = run("write-tree")
        rev = run("commit-tree", tree, *(["-p", rev] if rev else []), "-m", "Update reviewed OCR memory")
        run("push", url, rev + ":" + REF)
        run("update-ref", "refs/memory/preview", rev)
        m.write(m.LOCAL / "revision", rev)
    if action != "dry-run":
        for name, body in there.items():
            if body == here.get(name):
                base[name] = m.digest(body)
        m.write(BASE, json.dumps(base))
    return f"{action}: {len(compare(base, here, there))} differences; " + (rev[:10] or "no cached revision")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "fetch", "dry-run", "import", "publish"])
    parser.add_argument("names", nargs="*")
    parser.add_argument("--approved", action="store_true")
    args = parser.parse_args()
    if args.action in ("import", "publish") and (
            not args.approved or not args.names or not all(allowed(n) for n in args.names)):
        parser.error("Review notes, supply explicit paths relative to memory/ and --approved")
    try:
        with m.lock("sync"):
            print("Branch:", m.safe(m.git("branch", "--show-current")))
            status = sync(args.action, args.names, remote())
            print(status)
            if args.action != "dry-run":
                m.write(STATUS, m.now() + " " + status)
            m.log(status)
    except Exception as exc:
        status = "Sync stopped: " + type(exc).__name__ + ". Check connectivity, Git identity, note safety and conflicts."
        print(status)
        m.log(status)
        if args.action != "dry-run":
            m.write(STATUS, m.now() + " " + status)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
