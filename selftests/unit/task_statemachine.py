import asyncio
from unittest import IsolatedAsyncioTestCase

from avocado.core.exceptions import JobFailFast
from avocado.core.nrunner.runnable import Runnable
from avocado.core.nrunner.task import Task
from avocado.core.status.repo import StatusRepo
from avocado.core.task.runtime import RuntimeTask
from avocado.core.task.statemachine import TaskStateMachine, Worker

JOB_ID = "0000000000000000000000000000000000000000"


class FakeSpawner:
    def __init__(self, alive=False):
        self.alive = alive
        self.terminated = []
        self.state_machine = None

    def is_task_alive(self, _runtime_task):
        return self.alive

    async def wait_task(self, _runtime_task):
        return

    async def terminate_task(self, runtime_task):
        # Acquiring this lock proves Worker._terminate_tasks() does not hold it
        # while awaiting potentially slow spawner shutdown.
        if self.state_machine is not None:
            async with self.state_machine.lock:
                pass
        self.terminated.append(runtime_task)
        return True


def make_started_state():
    runnable = Runnable("noop", "noop")
    task = Task(runnable, identifier="1-noop", job_id=JOB_ID)
    task.setup_output_dir("/tmp/avocado-worker-state")
    runtime_task = RuntimeTask(task)
    status_repo = StatusRepo(JOB_ID)
    state_machine = TaskStateMachine([runtime_task], status_repo)
    state_machine.requested.clear()
    state_machine.started.append(runtime_task)
    return runtime_task, status_repo, state_machine


class WorkerTerminalStatus(IsolatedAsyncioTestCase):
    async def test_termination_owns_task_during_terminal_grace(self):
        """Tasks awaiting a result must remain reachable by job termination."""
        runtime_task, status_repo, state_machine = make_started_state()
        spawner = FakeSpawner()
        spawner.state_machine = state_machine
        monitor_worker = Worker(state_machine, spawner)
        monitor_task = asyncio.create_task(monitor_worker.monitor())

        for _ in range(10):
            if state_machine.monitored:
                break
            await asyncio.sleep(0)
        self.assertEqual(state_machine.monitored, [runtime_task])

        terminate_worker = Worker(state_machine, spawner)
        await asyncio.wait_for(terminate_worker.terminate_tasks_interrupted(), 0.5)
        await asyncio.wait_for(monitor_task, 0.5)

        self.assertEqual(spawner.terminated, [runtime_task])
        self.assertEqual(state_machine.monitored, [])
        self.assertEqual(
            status_repo.get_finished_task_data("1-noop")["result"], "interrupted"
        )
        self.assertEqual(
            [item["status"] for item in status_repo.get_all_task_data("1-noop")],
            ["started", "running", "finished"],
        )

    async def test_failfast_finalizes_current_task_before_raising(self):
        """Finalize the failing task before failfast interrupts normal processing."""
        runtime_task, status_repo, state_machine = make_started_state()
        status_repo.process_message(
            {
                "id": "1-noop",
                "job_id": JOB_ID,
                "status": "finished",
                "result": "fail",
                "time": 1.0,
            }
        )
        worker = Worker(state_machine, FakeSpawner(), failfast=True)

        with self.assertRaises(JobFailFast):
            await asyncio.wait_for(worker.monitor(), 0.5)

        self.assertEqual(runtime_task.result, "fail")
        self.assertEqual(state_machine.finished, [runtime_task])
        self.assertEqual(state_machine.monitored, [])
