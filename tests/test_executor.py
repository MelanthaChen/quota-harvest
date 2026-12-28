from quota_harvest.executor import Executor
from quota_harvest.models import Task


def test_dry_run_executes_nothing(tmp_path):
    marker = tmp_path / "ran.txt"
    task = Task(id="t", title="t",
                command=["python3", "-c", f"open({str(marker)!r}, 'w').write('x')"])
    ex = Executor(tmp_path / "state", dry_run=True)
    result = ex.run_unit(task)
    assert result.executed is False
    assert not marker.exists()


def test_execute_runs_and_releases_lock(tmp_path):
    marker = tmp_path / "ran.txt"
    task = Task(id="t", title="t",
                command=["python3", "-c", f"open({str(marker)!r}, 'w').write('x')"])
    ex = Executor(tmp_path / "state", dry_run=False)
    result = ex.run_unit(task)
    assert result.executed is True and result.returncode == 0
    assert marker.exists()
    assert not ex.lock_path.exists()
