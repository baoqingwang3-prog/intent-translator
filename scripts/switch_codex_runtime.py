"""Switch approved side-by-side Codex runtimes. Python 3.11+, trusted local manifest."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

if sys.version_info >= (3, 11):
    import tomllib

SERVER = "intent-translator"
VERSION = re.compile(r"\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?")


def check(ok, why):
    if not ok:
        raise ValueError(why)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def skill_digest(root):
    """Hash names and contents, excluding only the marker and interpreter caches."""
    files = {}
    for file in root.rglob("*"):
        if "__pycache__" in file.parts or file == root / "VERSION":
            continue
        check(not file.is_symlink(), "unexpected link in Skill")
        if file.is_file():
            data = file.read_bytes()
            if b"\0" not in data:
                data = data.replace(b"\r\n", b"\n")
            files[file.relative_to(root).as_posix()] = sha(data)
    check("SKILL.md" in files, "missing Skill")
    return sha(json.dumps(files, sort_keys=True, separators=(",", ":")).encode())


def atomic(path, old, new):
    check(not path.is_symlink(), "unexpected symlink")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".switch-", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if old is None:
            check(not path.exists(), "unexpected pending transaction")
        else:
            check(path.read_bytes() == old, "concurrent modification")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextlib.contextmanager
def exclusive(path):
    """The OS releases the lock if the switcher crashes."""
    with path.open("a+b") as f:
        if not f.tell():
            f.write(b"0")
            f.flush()
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Transaction:
    """Only Skill markers and the runtime pointer are writable. Keep host config out of the journal."""
    def __init__(self, root, paths):
        self.journal = root / "switch.pending.json"
        self.paths = paths

    def read(self):
        return {key: path.read_bytes() for key, path in self.paths.items()}

    def encode(self, before, after):
        entries = {key: [str(p.resolve()), before[key].hex(), after[key].hex()]
                   for key, p in self.paths.items()}
        return json.dumps({"format": 1, "entries": entries}, sort_keys=True).encode()

    def restore(self):
        raw = self.journal.read_bytes()
        record = json.loads(raw)
        check(isinstance(record, dict) and set(record) == {"payload", "sha256"}
              and isinstance(record["payload"], str) and sha(record["payload"].encode()) == record["sha256"],
              "damaged recovery journal")
        entries = json.loads(record["payload"])["entries"]
        check(isinstance(entries, dict) and entries.keys() == self.paths.keys(), "incomplete recovery journal")
        before, after = {}, {}
        for name, row in entries.items():
            check(isinstance(row, list) and len(row) == 3 and all(isinstance(x, str) for x in row), "invalid journal record")
            before[name], after[name] = bytes.fromhex(row[1]), bytes.fromhex(row[2])
        check(self.encode(before, after) == record["payload"].encode(), "recovery inventory changed")
        current = self.read()
        for k, value in current.items():
            check(value in (before[k], after[k]), "manual reconciliation required for " + k)
        for k in reversed(self.paths):
            if current[k] != before[k]:
                atomic(self.paths[k], current[k], before[k])
        check(self.read() == before and self.journal.read_bytes() == raw, "recovery not verified")
        self.journal.unlink()

    def apply(self, before, after, verify):
        if before == after:
            return verify()
        payload = self.encode(before, after)
        raw = json.dumps({"payload": payload.decode(), "sha256": sha(payload)}).encode()
        atomic(self.journal, None, raw)
        try:
            for key, path in self.paths.items():
                if before[key] != after[key]:
                    atomic(path, before[key], after[key])
            result = verify()
            check(self.read() == after and self.journal.read_bytes() == raw, "changed during switch")
            self.journal.unlink()
            return result
        except BaseException:
            self.restore()
            raise


# Inspect the actual target interpreter, not imports in the management process.
INSPECT = """
import json, sys
from pathlib import Path
from importlib.metadata import version
from intent_translator_mcp import version as module
from intent_translator_mcp.runtime_status import candidate_skill_dirs
print(json.dumps([version("intent-translator-mcp"), module.__version__,
                  Path(module.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()),
                  [str(p.resolve()) for p in candidate_skill_dirs()]]))
"""

PROBE = """
import asyncio, json, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
    command, env = json.loads(sys.stdin.buffer.read())
    async with stdio_client(StdioServerParameters(command=command, args=[], env=env)) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            result = await session.call_tool("intent_compile", {"request": {
                "utterance":"Summarize the paragraph.", "context":"Read only text summary.",
                "include_diagnostics":True, "semantic_mode":"off"}})
            if result.isError or not result.structuredContent:
                raise RuntimeError("MCP handshake failed")
            print(json.dumps(result.structuredContent["runtime_status"]))
asyncio.run(asyncio.wait_for(main(), timeout=55))
"""


def execute(argv, env, payload=None):
    proc = subprocess.run(argv, env=env, input=payload or b"", capture_output=True, timeout=75)
    stage = "MCP smoke test" if argv[-1] == PROBE else "package inspection" if argv[-1] == INSPECT else "Codex CLI"
    check(proc.returncode == 0, f"{stage} failed (exit {proc.returncode})")
    return json.loads(proc.stdout)


def validate_status(status, expected, count):
    versions = status["versions"]
    check(status["state"] == "active" and status["active"] and status["mcp_connected"]
          and not any(status[k] for k in ("stale_runtime", "degraded", "restart_required")),
          "live MCP reported a stale or degraded runtime")
    check(all(versions[k] == expected for k in ("package", "actual_runtime", "installed_runtime", "active_skill"))
          and versions["skill_copies"] == [expected] * count, "live version mismatch")


class Manager:
    def __init__(self, config):
        self.root = Path(config["runtime_root"])
        self.launcher = Path(config["launcher"])
        self.launcher_sha = config["launcher_sha256"]
        self.registrations = [Path(config[k]) for k in ("codex_config", "template")]
        self.skills = [Path(p).resolve(strict=True) for p in config["skills"]]
        check(self.root.is_absolute() and all(Path(p).is_absolute() for p in config["skills"]),
              "absolute paths required")
        check(self.skills and len(set(self.skills)) == len(self.skills), "missing or duplicate Skills")
        paths = {f"skill{i}": p / "VERSION" for i, p in enumerate(self.skills)}
        paths["state"] = self.root / "current.json"
        files = [*paths.values(), *self.registrations, self.launcher]
        check(all(p.is_absolute() and p.is_file() and not p.is_symlink() for p in files),
              "missing or non-regular installation file")
        check(len(set(p.resolve() for p in files)) == len(files), "overlapping installation files")
        self.tx = Transaction(self.root, paths)
        self.releases = config["releases"]
        self.versions = {}
        for label, item in self.releases.items():
            version = item["version"]
            check(label not in ("serve", "status", "recover") and VERSION.fullmatch(version)
                  and version not in self.versions, "invalid or duplicate release")
            self.versions[version] = label

    def folder(self, version):
        return self.root / "runtimes" / version

    def registration(self, file):
        spec = tomllib.loads(file.read_text("utf-8-sig"))["mcp_servers"][SERVER]
        check(spec.get("enabled", True) and spec.get("args", []) == []
              and Path(spec["command"]) == self.launcher, "unapproved Codex launcher")
        env = spec.get("env", {})
        check(env.get("PYTHONUTF8") == "1" and env.get("PYTHONIOENCODING") == "utf-8"
              and env.get("INTENT_TRANSLATOR_HOST") == "codex", "unexpected Codex host or encoding")
        skill = Path(env.get("INTENT_TRANSLATOR_SKILL_DIR", ""))
        check(skill.is_absolute() and skill.resolve() == self.skills[0],
              "active Skill path changed")
        return env

    def inventory(self, version):
        item = self.releases[self.versions[version]]
        check(sha(self.launcher.read_bytes()) == self.launcher_sha, "changed stable launcher")
        for file, expected in item.get("dependencies", {}).items():
            check(Path(file).is_absolute() and sha(Path(file).read_bytes()) == expected,
                  "changed launcher dependency")
        for path in self.skills:
            check(skill_digest(path) == item["skill_sha256"], "Skill contents differ, install matching files first")
        name = item["entry"]
        check(name and Path(name).name == name and not Path(name).drive, "invalid runtime entry")
        directory = self.folder(version) / "venv" / ("Scripts" if os.name == "nt" else "bin")
        entry = directory / name
        check(entry.is_file() and entry != self.launcher and sha(entry.read_bytes()) == item["entry_sha256"],
              "missing or changed runtime entry point")
        return directory, [str(entry), *item.get("args", [])]

    def inspect(self, version, env):
        directory, _ = self.inventory(version)
        python = directory / ("python.exe" if os.name == "nt" else "python")
        argv = [str(python), "-I", "-B", "-X", "utf8", "-c"]
        actual = execute([*argv, INSPECT], {**os.environ, **env})
        check(actual[:3] == [version, version, True], "interpreter or package version mismatch")
        check(list(map(Path, actual[3])) == self.skills, "Skill discovery differs from approved inventory")
        return argv

    def read_state(self, snapshot):
        state = json.loads(snapshot["state"])
        check(state["version"] in self.versions and Path(state["command"]) == self.launcher
              and Path(state["runtime"]) == self.folder(state["version"]), "unmanaged installation state")
        return state

    def serve(self):
        # Ordinary connections cannot use a half-applied or interrupted deployment.
        journal = self.tx.journal
        token = os.environ.pop("INTENT_SWITCH_PROBE", None)
        if journal.exists():
            check(token == sha(journal.read_bytes()), "unfinished switch, retry or recover")
        snapshot = self.tx.read()
        version = self.read_state(snapshot)["version"]
        check(all(snapshot[f"skill{i}"].decode("utf-8-sig").strip() == version for i in range(len(self.skills))),
              "inconsistent Skill markers")
        _, argv = self.inventory(version)
        check(snapshot == self.tx.read(), "switch in progress")
        os.execv(argv[0], argv)

    def verify(self, version, env, argv):
        cli = shutil.which("codex.exe") or shutil.which("codex")
        check(cli, "Codex CLI not found")
        registered = execute([cli, "mcp", "get", SERVER, "--json"], dict(os.environ))
        transport = registered["transport"]
        check(registered.get("enabled", True) and transport["type"] == "stdio"
              and Path(transport["command"]) == self.launcher and transport["args"] == []
              and transport["env"] == env, "Codex registration mismatch")
        probe_env = dict(env)
        if self.tx.journal.exists():
            probe_env["INTENT_SWITCH_PROBE"] = sha(self.tx.journal.read_bytes())
        status = execute([*argv, PROBE], dict(os.environ), json.dumps([str(self.launcher), probe_env]).encode())
        validate_status(status, version, len(self.skills))
        self.inspect(version, env)
        check(all(self.registration(p) == env for p in self.registrations), "registration changed during switch")
        return dict(target=self.versions[version], version=version, codex_registration="matched",
                    skill_copies=len(self.skills), fresh_process=status["state"],
                    existing_sessions="unverified", reload_if_stale=True)

    def run(self, action):
        check(action in ("status", "recover") or action in self.releases, "unknown target")
        with exclusive(self.root / "switch.lock"):
            recovered = self.tx.journal.exists()
            if recovered:
                check(action == "recover", "incomplete switch, run recover")
                self.tx.restore()
            env, template = (self.registration(p) for p in self.registrations)
            check(env == template, "template environment differs from registration")
            before = self.tx.read()
            state = self.read_state(before)
            current = self.versions[state["version"]]
            readonly = action in ("status", "recover")
            item = self.releases[current if readonly else action]
            version = item["version"]
            argv = self.inspect(version, env)
            after = dict(before)
            for i in range(len(self.skills)):
                key = f"skill{i}"
                old = before[key].decode("utf-8-sig").strip()
                check(old in self.versions, "unknown Skill version")
                if old != version:
                    after[key] = (version + "\n").encode()
            next_state = dict(state, version=version, runtime=str(self.folder(version)))
            if "installed_at" in item:
                next_state["installed_at"] = item["installed_at"]
            elif version != state["version"]:
                next_state.pop("installed_at", None)
            if next_state != state:
                after["state"] = (json.dumps(next_state, indent=2) + "\n").encode()
            if readonly:
                drift = [key for key in before if before[key] != after[key]]
                check(not drift, "out of sync: " + ", ".join(drift))

            def verify():
                result = self.verify(version, env, argv)
                check(self.tx.read() == after, "changed during verification")
                return dict(result, previous=current, changed=before != after, recovered=recovered)

            return self.tx.apply(before, after, verify)



def check_destination(config, destination, defaults):
    # New copies in any default discovery root change the running host's inventory.
    protected = [Path(p).resolve() for p in config["skills"]]
    protected.extend((p / SERVER).resolve() for p in defaults)
    path = (destination / SERVER).resolve()
    check(not any(path == p or path in p.parents or p in path.parents for p in protected),
          "managed Skill inventory, use the runtime switcher")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="status")
    parser.add_argument("--manifest", type=Path, default=Path(__file__).with_name("switch-manifest.json"))
    parser.add_argument("--check-destination", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        config = json.loads(args.manifest.read_bytes())
        if args.check_destination:
            check_destination(config, args.check_destination[0], args.check_destination[1:])
            return 0
        check(sys.version_info >= (3, 11), "switcher requires Python 3.11+")
        manager = Manager(config)
        if args.action == "serve":
            manager.serve()
        else:
            print(json.dumps(manager.run(args.action)))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"Switch failed ({type(exc).__name__}): {exc}" if type(exc) is ValueError
              else f"Switch failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
