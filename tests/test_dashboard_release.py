from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import pytest
from scripts import dashboard_release as release


@pytest.fixture
def project(tmp_path):
    for file in ("app/main.py", "app/static/js/test.js", "etl/daily_update_runner.py",
                 "scripts/notify_daily_task_dingtalk.py", "requirements.txt", "config/replenishment_advance.json",
                 "scripts/dashboard_env.ps1", "config/database.ini", "logs/a.log", "data/page_usage.sqlite3"):
        p = tmp_path / file
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}" if p.suffix == ".json" else "x=1", encoding="utf8")
    return tmp_path


def test_directory_is_detached_and_secrets_are_never_copied(project):
    one = release.build(project)
    snapshot = project / release.STORE / one
    for path in ("scripts/dashboard_env.ps1", "config/database.ini", "logs", "data"):
        assert not (snapshot / path).exists()
    assert release.build(project) == one
    release.activate(project, one)
    (project / "app/main.py").write_text("x=2")
    two = release.build(project)
    assert two != one and release.resolve(project) == one
    assert (snapshot / "app/main.py").read_text() == "x=1"
    release.activate(project, two)
    release.activate(project, two)
    assert release.resolve(project) == two
    assert release.rollback(project) == one
    assert release.resolve(project) == one


def test_incomplete_or_changed_package_cannot_be_selected(project):
    one = release.build(project)
    release.activate(project, one)
    (project / "app/main.py").write_text("x=2")
    two = release.build(project)
    (project / release.STORE / two / "app/main.py").write_text("x=3")
    with pytest.raises(ValueError):
        release.activate(project, two)
    assert release.resolve(project) == one
    (project / release.STORE / one / "etl/injected.py").write_text("")
    with pytest.raises(ValueError):
        release.resolve(project)
    (project / release.STORE / "active.json").write_text(json.dumps({"active": "../outside"}))
    with pytest.raises(ValueError):
        release.resolve(project)


def test_no_release_for_invalid_python_or_incomplete_build(project):
    (project / "app/main.py").write_text("def bad ...")
    with pytest.raises(SyntaxError):
        release.build(project)
    (project / "app/main.py").unlink()
    with pytest.raises(ValueError):
        release.build(project)
    assert not (project / release.STORE / 'active.json').exists()


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.mark.skipif(os.name != "nt", reason="Windows launchers")
def test_published_task_uses_selected_code_host_state_and_fails_closed(project):
    for name in ("dashboard_release.py", "dashboard_runtime.ps1", "run_daily_update_task.ps1"):
        shutil.copyfile(SCRIPTS / name, project / "scripts" / name)
    (project / "scripts/dashboard_env.ps1").write_text(
        "function Get-DashboardProjectRoot { $env:TEST_ROOT }\n"
        "function Get-DashboardPython { $env:TEST_PYTHON }\n", encoding="utf-8-sig")
    runner = "etl/daily_update_runner.py"
    (project / runner).write_text(
        "import sys,os,json,pathlib\n"
        "p=pathlib.Path(os.environ['DASHBOARD_STATE_ROOT'])\n"
        "(p/'capture.json').write_text(json.dumps([pathlib.Path.cwd().name, "
        "os.environ['DASHBOARD_RELEASE_ID'], sys.argv[1:], sys.dont_write_bytecode]))\n")
    v = release.activate(project, release.build(project))
    (project / runner).write_text('raise RuntimeError("development copy was launched")')
    args = ["--dry-run", "--no-notify", "--serial"]
    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               str(project / "scripts/run_daily_update_task.ps1"), *args]
    env = dict(os.environ, TEST_ROOT=str(project), TEST_PYTHON=sys.executable)

    def run():
        return subprocess.run(command, cwd=project, env=env, capture_output=True, timeout=30)

    result = run()
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    capture = project / "capture.json"
    assert json.loads(capture.read_bytes()) == [v, v, args, True]
    assert release.resolve(project) == v
    capture.unlink()
    (project / release.STORE / v / "extra.py").write_text("pass")
    assert run().returncode != 0
    assert not capture.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows launchers")
def test_test_server_refuses_formal_port_even_if_local_overrides_it(project):
    for name in ("dashboard_runtime.ps1", "run_web_server_test.ps1"):
        shutil.copyfile(SCRIPTS / name, project / "scripts" / name)
    (project / "scripts/dashboard_env.ps1").write_text(
        "$env:DASHBOARD_PORT='18001'\n"
        "function Get-DashboardProjectRoot { $env:TEST_ROOT }\n"
        "function Get-DashboardPython { 'unused' }\n"
        "function Get-NetTCPConnection { throw 'listener queried' }\n"
        "function Stop-Process { throw 'process touched' }\n")
    (project / "scripts/dashboard_env.test.ps1").write_text("$env:DASHBOARD_PORT='18001'")
    run = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                          str(project / "scripts/run_web_server_test.ps1")],
                         cwd=project, env=dict(os.environ, TEST_ROOT=str(project)), capture_output=True, timeout=30)
    assert run.returncode != 0
    assert b"test server cannot use the application port" in run.stderr


def test_verified_package_serves_every_registered_page_and_its_own_assets(tmp_path):
    """Smoke-test a detached build with no local .env, DB, code path or cached bytecode."""
    root = SCRIPTS.parent
    for relative, source in release._walk(root):
        dest = tmp_path / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    v = release.build(tmp_path)
    package = tmp_path / release.STORE / v
    smoke = r"""
from html.parser import HTMLParser
from urllib.parse import urlsplit
from fastapi.testclient import TestClient
from app.main import app
from app.services.page_usage import PAGE_REGISTRY
from etl.label_local_sql import baseline_sql
from etl.replenishment_queries import REPLENISHMENT_RESULT_SQL
from pathlib import Path

assert baseline_sql() and REPLENISHMENT_RESULT_SQL
version = Path.cwd().name
client = TestClient(app)
assert client.get('/health').json() == dict(status="ok", release=version)
assets = set()
class StaticAssets(HTMLParser):
    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in ('src', 'href') and value:
                assert "cdn.jsdelivr.net" not in value, value
                path = urlsplit(value).path
                if path.startswith('/static/'):
                    assert path.startswith('/static/v-' + version + '/'), path
                    assets.add(path)
for page in PAGE_REGISTRY:
    response = client.get(page["path"])
    assert response.status_code == 200, page["path"]
    StaticAssets().feed(response.text)
assert assets
for path in assets:
    asset = client.get(path)
    assert asset.status_code == 200 and "immutable" in asset.headers["cache-control"], path
assert "immutable" not in client.get("/static/js/common.js").headers.get("cache-control", "")
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DASHBOARD_", "MYSQL", "PYTHONPATH"))}
    env.update(DASHBOARD_RELEASE_ID=v, DASHBOARD_STATE_ROOT=str(tmp_path), PYTHONNOUSERSITE="1")
    subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", smoke], env=env, cwd=package, check=True, timeout=60)
    assert release.verify(tmp_path, v) == v
