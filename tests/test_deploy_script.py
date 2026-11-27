"""deploy/deploy.sh must never leave the running bot on a broken virtualenv (#39).

The script is run for real against a temp directory. `ssh` runs its command
locally, and `sudo`, `rsync` and `python3 -m venv` are replaced by shims that
record what they were asked to do.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
DEPLOY = REPO / "deploy" / "deploy.sh"

SHIMS = {
    # ssh <host> <command>: run the command here instead of on the Pi.
    "ssh": '#!/usr/bin/env bash\nshift\nexec bash -c "$1"\n',
    "rsync": "#!/usr/bin/env bash\nexit 0\n",
    # sudo: log every call; only `systemctl is-active` reports state.
    "sudo": (
        "#!/usr/bin/env bash\n"
        'echo "$*" >> "$SHIM_LOG"\n'
        'if [ "$1" = systemctl ] && [ "$2" = is-active ]; then\n'
        '  [ -z "$SERVICE_DOWN" ]; exit $?\n'
        "fi\n"
        "exit 0\n"
    ),
    "sleep": "#!/usr/bin/env bash\nexit 0\n",
    # python3 -m venv [--clear] DIR: a fake venv whose pip fails when FAIL_PIP is set.
    "python3": (
        "#!/usr/bin/env bash\n"
        '[ "$1 $2" = "-m venv" ] || exit 2\n'
        'dir="$3"\n'
        # --clear empties an existing venv, which is the #39 failure mode.
        'if [ "$3" = --clear ]; then dir="$4"; rm -rf "$dir"; fi\n'
        'mkdir -p "$dir/bin"\n'
        "printf '#!/usr/bin/env bash\\n[ -z \"$FAIL_PIP\" ]\\n' > \"$dir/bin/pip\"\n"
        'chmod +x "$dir/bin/pip"\n'
    ),
}


@pytest.fixture
def env(tmp_path):
    shims = tmp_path / "shims"
    shims.mkdir()
    for name, body in SHIMS.items():
        p = shims / name
        p.write_text(body)
        p.chmod(0o755)
    deploy_path = tmp_path / "opt"
    deploy_path.mkdir()
    workdir = tmp_path / "checkout"
    workdir.mkdir()
    return {
        "PATH": f"{shims}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "PI_USER": "pi",
        "PI_HOST": "pi.local",
        "DEPLOY_PATH": str(deploy_path),
        "SERVICE_NAME": "cryptotrader-test",
        "SHIM_LOG": str(tmp_path / "sudo.log"),
        "_workdir": str(workdir),
    }


def deploy(env: dict, sha: str, **extra: str) -> subprocess.CompletedProcess:
    run_env = {k: v for k, v in env.items() if not k.startswith("_")}
    run_env.update(CI_COMMIT_SHORT_SHA=sha, **extra)
    return subprocess.run(["bash", str(DEPLOY)], cwd=env["_workdir"], env=run_env,
                          capture_output=True, text=True)


def sudo_calls(env: dict) -> str:
    log = Path(env["SHIM_LOG"])
    return log.read_text() if log.exists() else ""


def test_legacy_venv_dir_is_kept_and_replaced_by_a_symlink(env):
    opt = Path(env["DEPLOY_PATH"])
    (opt / "venv" / "bin").mkdir(parents=True)
    (opt / "venv" / "marker").write_text("old")

    r = deploy(env, "aaa1111")

    assert r.returncode == 0, r.stdout + r.stderr
    venv = opt / "venv"
    assert venv.is_symlink()
    assert os.readlink(venv).startswith("venvs/aaa1111-")
    legacy = [d for d in (opt / "venvs").iterdir() if d.name.startswith("legacy-")]
    assert len(legacy) == 1 and (legacy[0] / "marker").read_text() == "old"


def test_failed_install_never_stops_the_bot_or_touches_its_venv(env):
    opt = Path(env["DEPLOY_PATH"])
    (opt / "venv" / "bin").mkdir(parents=True)
    (opt / "venv" / "marker").write_text("live")

    r = deploy(env, "bbb2222", FAIL_PIP="1")

    assert r.returncode != 0
    assert "systemctl stop" not in sudo_calls(env)
    assert not (opt / "venv").is_symlink()
    assert (opt / "venv" / "marker").read_text() == "live"


def test_prune_keeps_only_the_live_venv_and_its_predecessor(env):
    opt = Path(env["DEPLOY_PATH"])
    for sha in ("c1", "c2", "c3"):
        assert deploy(env, sha).returncode == 0

    kept = sorted(d.name.split("-")[0] for d in (opt / "venvs").iterdir() if d.is_dir())
    assert kept == ["c2", "c3"]
    assert os.readlink(opt / "venv").startswith("venvs/c3-")


def test_service_down_after_restart_fails_and_keeps_rollback_venvs(env):
    opt = Path(env["DEPLOY_PATH"])
    assert deploy(env, "d1").returncode == 0
    assert deploy(env, "d2").returncode == 0

    r = deploy(env, "d3", SERVICE_DOWN="1")

    assert r.returncode != 0
    names = sorted(d.name.split("-")[0] for d in (opt / "venvs").iterdir() if d.is_dir())
    assert names == ["d1", "d2", "d3"], "nothing pruned when the new build is not up"
