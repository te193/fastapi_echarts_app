"""Build and select a verified, private local runtime. Never copies credentials or live data."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

STORE = ".dashboard-releases"
REQUIRED = ("app/main.py", "etl/daily_update_runner.py", "scripts/notify_daily_task_dingtalk.py", "requirements.txt")
INCLUDE = ("app/**/*.py", "app/static/**/*", "app/templates/**/*.html",
           "etl/**/*.py", "etl/sql/**/*.sql", "etl/label_local_dictionary.json",
           "dashboard_core/**/*.py", "sqlcode/**/*.sql",
           "config/replenishment_*.json", "scripts/notify_daily_task_dingtalk.py", "requirements.txt")


def _walk(root):
    for pattern in INCLUDE:
        for path in sorted(root.glob(pattern)):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if path.suffix.lower() in (".ini", ".env", ".pem", ".pfx", ".key") or path.name.startswith(".env"):
                raise ValueError("private configuration must not be placed in the application assets")
            if path.resolve() != path.absolute():
                raise ValueError("runtime paths may not be linked outside the snapshot")
            yield path.relative_to(root).as_posix(), path


def _signature(files):
    if set(REQUIRED) - files.keys():
        raise ValueError("incomplete release")
    return sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:20]


def _check_id(version):
    if not isinstance(version, str) or not re.fullmatch("[0-9a-f]{20}", version):
        raise ValueError("invalid release id")


def verify(root: Path, version: str) -> str:
    _check_id(version)
    package = root / STORE / version
    if package.resolve() != package.absolute():
        raise ValueError("unexpected package location")
    path = package / "manifest.json"
    if path.is_symlink():
        raise ValueError("linked manifest")
    manifest = json.loads(path.read_bytes())
    actual = {name: sha256(path.read_bytes()).hexdigest() for name, path in _walk(package)}
    # Verify the complete package tree, including unexpected files outside allowlisted globs.
    for item in package.rglob("*"):
        if item.is_symlink() or item.resolve() != item.absolute():
            raise ValueError("unexpected link in runtime")
        if item.is_file() and item != path and item.relative_to(package).as_posix() not in actual:
            raise ValueError("unexpected file in runtime")
    if actual != manifest["files"] or _signature(actual) != version:
        raise ValueError(f"release {version} differs from its manifest")
    return version


def build(root: Path) -> str:
    store = root / STORE
    store.mkdir(exist_ok=True)
    if store.resolve() != store.absolute():
        raise ValueError("unexpected release store location")
    with TemporaryDirectory(prefix=".build-", dir=store) as tmp:
        candidate = Path(tmp) / "package"
        files = {}
        for name, path in _walk(root):
            content = path.read_bytes()
            if path.suffix == ".py":
                compile(content, name, "exec")
            if path.suffix == ".json":
                json.loads(content.decode("utf-8-sig"))
            output = candidate / name
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(content)
            files[name] = sha256(content).hexdigest()
        version = _signature(files)
        if not (store / version).exists():
            manifest = {"built_at": datetime.now(timezone.utc).isoformat(), "files": files}
            (candidate / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")
            candidate.rename(store / version)
    return verify(root, version)


def _pointer(root):
    return json.loads((root / STORE / "active.json").read_bytes())


def resolve(root):
    return verify(root, _pointer(root)["active"])


def activate(root: Path, version: str) -> str:
    verify(root, version)
    store = root / STORE
    current = _pointer(root)["active"] if (store / "active.json").exists() else None
    if current == version:
        return version
    if current is not None:
        _check_id(current)
    pending = store / (uuid4().hex + ".tmp")
    try:
        with pending.open("x", encoding="utf8") as f:
            json.dump({"active": version, "previous": current}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(pending, store / "active.json")
    finally:
        pending.unlink(missing_ok=True)
    return version


def rollback(root):
    previous = _pointer(root).get("previous")
    if not previous:
        raise ValueError("no previous release available")
    return activate(root, previous)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd in ("build", "resolve", "activate", "rollback", "verify"):
        action = commands.add_parser(cmd)
        if cmd in ("verify", "activate"):
            action.add_argument("version")
    options = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if options.command in ("verify", "activate"):
        print((activate if options.command == "activate" else verify)(root, options.version))
    else:
        print({"build": build, "resolve": resolve, "rollback": rollback}[options.command](root))


if __name__ == "__main__":
    main()
