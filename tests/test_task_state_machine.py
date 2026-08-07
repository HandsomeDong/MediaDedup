from __future__ import annotations

from pathlib import Path
import threading

import pytest

from mediadedup.application.services import TaskApplicationService
from mediadedup.infrastructure.storage_health import StorageHealthService
from mediadedup.services.scanner import ScanService


def _project_job(database, root: Path, *, status: str = "running", phase: str = "features"):
    root.mkdir(exist_ok=True)
    project_id = database.create_project("状态流转项目", root)
    job_id = database.create_job("project_full", [root], project_id)
    database.update_job(job_id, status, processed=3, failed=0, total=10)
    database.set_job_phase(job_id, phase)
    database.set_project_scan_state(project_id, "paused" if status == "paused" else "scanning",
                                    job_id=job_id, done=3, total=10)
    return project_id, job_id


def _tasks(database, config):
    return TaskApplicationService(database, config, StorageHealthService(timeout_seconds=1))


def test_restart_paused_job_can_be_cancelled_and_releases_project(database, config, tmp_path: Path) -> None:
    project_id, job_id = _project_job(database, tmp_path / "重启后取消", status="paused")
    tasks = _tasks(database, config)

    tasks.cancel_job(job_id)

    with database.connect() as con:
        assert con.execute("SELECT status FROM scan_job WHERE id=?", (job_id,)).fetchone()[0] == "cancelled"
    assert database.get_project(project_id)["scan_state"] == "cancelled"
    database.delete_project(project_id)
    assert database.get_project(project_id) is None


def test_restart_paused_job_uses_durable_resume_path(database, config, tmp_path: Path) -> None:
    project_id, job_id = _project_job(database, tmp_path / "重启后恢复", status="paused")
    tasks = _tasks(database, config)
    started = []
    tasks._begin = lambda runner: started.append(runner) or "durable-resume"  # type: ignore[method-assign]

    assert tasks.resume_job(job_id) == "durable-resume"
    assert len(started) == 1
    assert database.get_project(project_id)["scan_state"] == "paused"


def test_completed_worker_cannot_be_paused_or_cancelled(database, config, tmp_path: Path) -> None:
    project_id, job_id = _project_job(database, tmp_path / "已经完成", status="completed",
                                      phase="completed")
    database.set_project_scan_state(project_id, "completed", job_id=job_id, done=10, total=10)
    tasks = _tasks(database, config)

    with pytest.raises(RuntimeError, match="不能暂停"):
        tasks.pause_job(job_id)
    with pytest.raises(RuntimeError, match="无需取消"):
        tasks.cancel_job(job_id)
    assert database.get_project(project_id)["scan_state"] == "completed"


def test_reconcile_repairs_legacy_completed_job_changed_to_paused(database, tmp_path: Path) -> None:
    project_id, job_id = _project_job(database, tmp_path / "旧版矛盾状态", status="paused",
                                      phase="completed")
    database.set_project_scan_state(project_id, "completed", job_id=job_id, done=10, total=10)

    assert database.reconcile_task_states() == 1

    with database.connect() as con:
        assert con.execute("SELECT status FROM scan_job WHERE id=?", (job_id,)).fetchone()[0] == "completed"
    assert database.get_project(project_id)["scan_state"] == "completed"
    database.delete_project(project_id)
    assert database.get_project(project_id) is None


def test_live_pause_and_resume_keep_job_and_project_in_sync(database, config, tmp_path: Path) -> None:
    project_id, job_id = _project_job(database, tmp_path / "进程内暂停恢复")
    tasks = _tasks(database, config)
    scanner = ScanService(database, config, tasks.storage)
    scanner._current_job_id = job_id

    class LiveThread:
        @staticmethod
        def is_alive() -> bool:
            return True

    tasks._scanner = scanner
    tasks._thread = LiveThread()  # type: ignore[assignment]
    tasks._operation_id = "live-operation"

    tasks.pause_job(job_id)
    with database.connect() as con:
        assert con.execute("SELECT status FROM scan_job WHERE id=?", (job_id,)).fetchone()[0] == "paused"
    assert database.get_project(project_id)["scan_state"] == "paused"

    assert tasks.resume_job(job_id) == "live-operation"
    with database.connect() as con:
        assert con.execute("SELECT status FROM scan_job WHERE id=?", (job_id,)).fetchone()[0] == "running"
    assert database.get_project(project_id)["scan_state"] == "scanning"


def test_finished_worker_reference_is_cleared_and_cannot_be_controlled(database, config) -> None:
    tasks = _tasks(database, config)
    entered = threading.Event()
    release = threading.Event()

    def runner(_scanner, _progress):
        entered.set()
        assert release.wait(2)
        return 0

    tasks._begin(runner)
    assert entered.wait(2)
    worker = tasks._thread
    release.set()
    assert worker is not None
    worker.join(2)

    assert tasks._scanner is None
    assert tasks._thread is None
    with pytest.raises(RuntimeError, match="没有运行中的任务"):
        tasks.pause()


def test_new_project_workflow_rejects_existing_paused_job(database, config, tmp_path: Path) -> None:
    project_id, job_id = _project_job(database, tmp_path / "冲突任务", status="paused")
    tasks = _tasks(database, config)

    with pytest.raises(RuntimeError, match=rf"任务 #{job_id}.*恢复或取消"):
        tasks.start_project_scan(project_id)
