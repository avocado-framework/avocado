import asyncio
import multiprocessing
import os
import signal
import sys
import time
import unittest
from unittest.mock import Mock, patch

from avocado.core.nrunner.runnable import Runnable
from avocado.core.result import Result
from avocado.core.status.repo import StatusRepo
from avocado.core.utils import messages
from avocado.plugins import runner_nrunner
from avocado.plugins.runners.avocado_instrumented import AvocadoInstrumentedTestRunner
from selftests.utils import skipUnlessPathExists


class Runner(unittest.TestCase):
    def test_runner_noop(self):
        runnable = Runnable("noop", None)
        runner_klass = runnable.pick_runner_class()
        runner = runner_klass()
        results = [status for status in runner.run(runnable)]
        last_result = results[-1]
        self.assertEqual(last_result["status"], "finished")
        self.assertIn("time", last_result)

    def test_runner_exec(self):
        runnable = Runnable(
            "exec-test", sys.executable, "-c", "import time; time.sleep(0.01)"
        )
        runner_klass = runnable.pick_runner_class()
        runner = runner_klass()
        results = [status for status in runner.run(runnable)]
        stdout_result = results[-3]
        stderr_result = results[-2]
        last_result = results[-1]
        self.assertEqual(stdout_result["type"], "stdout")
        self.assertEqual(stdout_result["log"], b"")
        self.assertEqual(stderr_result["type"], "stderr")
        self.assertEqual(stderr_result["log"], b"")
        self.assertEqual(last_result["status"], "finished")
        self.assertEqual(last_result["returncode"], 0)
        self.assertIn("time", last_result)

    def test_runner_exec_test_ok(self):
        runnable = Runnable(
            "exec-test", sys.executable, "-c", "import time; time.sleep(0.01)"
        )
        runner_klass = runnable.pick_runner_class()
        runner = runner_klass()
        results = [status for status in runner.run(runnable)]
        stdout_result = results[-3]
        stderr_result = results[-2]
        last_result = results[-1]
        self.assertEqual(stdout_result["type"], "stdout")
        self.assertEqual(stdout_result["log"], b"")
        self.assertEqual(stderr_result["type"], "stderr")
        self.assertEqual(stderr_result["log"], b"")
        self.assertEqual(last_result["status"], "finished")
        self.assertEqual(last_result["result"], "pass")
        self.assertEqual(last_result["returncode"], 0)
        self.assertIn("time", last_result)

    @skipUnlessPathExists("/bin/false")
    def test_runner_exec_test_fail(self):
        runnable = Runnable("exec-test", "/bin/false")
        runner_klass = runnable.pick_runner_class()
        runner = runner_klass()
        results = [status for status in runner.run(runnable)]
        stdout_result = results[-3]
        stderr_result = results[-2]
        last_result = results[-1]
        self.assertEqual(stdout_result["type"], "stdout")
        self.assertEqual(stdout_result["log"], b"")
        self.assertEqual(stderr_result["type"], "stderr")
        self.assertEqual(stderr_result["log"], b"")
        self.assertEqual(last_result["status"], "finished")
        self.assertEqual(last_result["result"], "fail")
        self.assertEqual(last_result["returncode"], 1)
        self.assertIn("time", last_result)

    def test_runner_python_unittest_ok(self):
        runnable = Runnable(
            "python-unittest", "selftests/.data/unittests.py:First.test_pass"
        )
        runner_klass = runnable.pick_runner_class()
        runner = runner_klass()
        results = [status for status in runner.run(runnable)]
        output1 = (
            b"----------------------------------------------------------------------\n"
            b"Ran 1 test in "
        )
        output2 = b"s\n\nOK\n"
        output = results[-2]
        result = results[-1]
        self.assertEqual(result["status"], "finished")
        self.assertEqual(result["result"], "pass")
        self.assertTrue(output["log"].startswith(output1), "Start of output differs")
        self.assertTrue(output["log"].endswith(output2), "End of output differs")

    def test_runner_python_unittest_fail(self):
        runnable = Runnable(
            "python-unittest", "selftests/.data/unittests.py:Second.test_fail"
        )
        runner_klass = runnable.pick_runner_class()
        runner = runner_klass()
        results = [status for status in runner.run(runnable)]
        if sys.version_info < (3, 11):
            output1 = (
                b"======================================================================\n"
                b"FAIL: test_fail (unittests.Second)\n"
            )
        else:
            output1 = (
                b"======================================================================\n"
                b"FAIL: test_fail (unittests.Second.test_fail)\n"
            )
        output2 = b"\n\nFAILED (failures=1)\n"
        output = results[-2]
        result = results[-1]
        self.assertEqual(result["status"], "finished")
        self.assertEqual(result["result"], "fail")
        self.assertTrue(output["log"].startswith(output1), "Start of output differs")
        self.assertTrue(output["log"].endswith(output2), "End of output differs")

    def test_runner_python_unittest_skip(self):
        runnable = Runnable(
            "python-unittest", "selftests/.data/unittests.py:Second.test_skip"
        )
        runner_klass = runnable.pick_runner_class()
        runner = runner_klass()
        results = [status for status in runner.run(runnable)]
        if sys.version_info == (3, 12, 1):
            output1 = (
                b"----------------------------------------------------------------------\n"
                b"Ran 0 tests in "
            )
            output2 = b"\n\nNO TESTS RAN (skipped=1)\n"
        else:
            output1 = (
                b"----------------------------------------------------------------------\n"
                b"Ran 1 test in "
            )
            output2 = b"s\n\nOK (skipped=1)\n"
        output = results[-2]
        result = results[-1]
        self.assertEqual(result["status"], "finished")
        self.assertEqual(result["result"], "skip")
        self.assertTrue(output["log"].startswith(output1), "Start of output differs")
        self.assertTrue(output["log"].endswith(output2), "End of output differs")

    def test_runner_python_unittest_error(self):
        runnable = Runnable("python-unittest", "error")
        runner_klass = runnable.pick_runner_class()
        runner = runner_klass()
        results = [status for status in runner.run(runnable)]
        output = "Invalid URI: could not be converted to an unittest dotted name."
        result = results[-1]
        self.assertEqual(result["status"], "finished")
        self.assertEqual(result["result"], "error")
        self.assertEqual(result["fail_reason"], output)

    def test_runner_python_unittest_empty_uri_error(self):
        runnable = Runnable("python-unittest", "")
        runner_klass = runnable.pick_runner_class()
        runner = runner_klass()
        results = [status for status in runner.run(runnable)]
        output = "Invalid URI: could not be converted to an unittest dotted name."
        result = results[-1]
        self.assertEqual(result["status"], "finished")
        self.assertEqual(result["result"], "error")
        self.assertEqual(result["fail_reason"], output)


@skipUnlessPathExists("/bin/sh")
class RunnerCommandSelection(unittest.TestCase):
    def setUp(self):
        self.kind = "mykind"

    @unittest.skipIf(
        sys.platform.startswith("darwin"),
        "echo implementation under darwin lacks the -n feature",
    )
    def test_is_task_kind_supported(self):
        cmd = [
            "sh",
            "-c",
            'test $0 = capabilities && echo -n {\\"runnables\\": [\\"mykind\\"]}',
        ]
        self.assertTrue(Runnable.is_kind_supported_by_runner_command(self.kind, cmd))

    def test_is_task_kind_supported_other_kind(self):
        cmd = [
            "sh",
            "-c",
            'test $0 = capabilities && echo -n {\\"runnables\\": [\\"otherkind\\"]}',
        ]
        self.assertFalse(Runnable.is_kind_supported_by_runner_command(self.kind, cmd))

    def test_is_task_kind_supported_no_output(self):
        cmd = ["sh", "-c", 'echo -n ""']
        self.assertFalse(Runnable.is_kind_supported_by_runner_command(self.kind, cmd))


class PickRunner(unittest.TestCase):
    def setUp(self):
        self.kind = "lets-image-a-kind"

    def test_pick_runner_command(self):
        runner = ["avocado-runner-lets-image-a-kind"]
        known = {"lets-image-a-kind": runner}
        self.assertEqual(Runnable.pick_runner_command(self.kind, known), runner)

    def test_pick_runner_command_empty(self):
        self.assertFalse(Runnable.pick_runner_command(self.kind, {}))


class RunnerStatusUpdate(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def runner_with_logs(count):
        runner = runner_nrunner.Runner()
        runner.status_repo = StatusRepo("job")
        for index in range(count):
            runner.status_repo.process_message(
                messages.LogMessage.get(str(index), id="1-noop", job_id="job")
            )
        return runner

    async def test_update_status_yields_after_bounded_batch(self):
        runner = self.runner_with_logs(3)
        runner._STATUS_MESSAGES_PER_EVENT_LOOP_TURN = 2
        runner.tsm = Mock()
        with patch.object(runner_nrunner, "MessageHandler") as handler:
            updater = asyncio.create_task(runner._update_status(Mock()))
            await asyncio.sleep(0)
            updater.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await updater

        self.assertEqual(handler.return_value.process_message.call_count, 2)

    async def test_wait_for_status_journal_tracks_actual_backlog(self):
        runner = self.runner_with_logs(1)
        runner.status_updater_task = asyncio.current_task()
        drain = asyncio.create_task(runner._wait_for_status_journal())
        # On Python 3.9-3.11, wait_for() schedules the first poll in another task.
        await asyncio.sleep(0.05)
        self.assertFalse(drain.done())

        runner.status_repo.status_journal_summary_pop()
        await asyncio.wait_for(drain, 0.5)

    def runner_for_shutdown(self):
        runner = self.runner_with_logs(1)
        runner.status_server = Mock(spec=runner_nrunner.StatusServer)
        runner.status_server_task = asyncio.create_task(asyncio.Event().wait())
        job = Mock(result=Result("job", None))
        job.result.tests_total = 1
        return runner, job

    async def test_shutdown_reconciles_results_on_updater_failure(self):
        runner, job = self.runner_for_shutdown()
        runner.status_updater_task = asyncio.get_running_loop().create_future()
        shutdown = asyncio.create_task(runner._shutdown_status_server(job))
        await asyncio.sleep(0.05)

        error = OSError("updater failed")
        runner.status_updater_task.set_exception(error)
        with self.assertRaises(OSError) as raised:
            await asyncio.wait_for(shutdown, 0.5)
        self.assertIs(raised.exception, error)
        self.assertEqual(job.result.skipped, 1)
        runner.status_server.close.assert_called_once_with()
        runner.status_server.wait_closed.assert_awaited_once_with()
        self.assertTrue(runner.status_server_task.cancelled())

    async def test_shutdown_stops_updater_before_reconciling_on_timeout(self):
        runner, job = self.runner_for_shutdown()
        runner._STATUS_JOURNAL_DRAIN_TIMEOUT = 0.02

        async def updater():
            try:
                await asyncio.Event().wait()
            finally:
                self.assertEqual(job.result.skipped, 0)

        runner.status_updater_task = asyncio.create_task(updater())
        with self.assertLogs(runner_nrunner.LOG_JOB, level="WARNING") as logs:
            await asyncio.wait_for(runner._shutdown_status_server(job), 0.5)
        self.assertIn("still contains 1 message", logs.output[0])
        self.assertTrue(runner.status_updater_task.cancelled())
        self.assertEqual(job.result.skipped, 1)


def _put_logs_and_finish(queue, logs, delay=0):
    time.sleep(delay)
    for log in logs:
        queue.put(messages.LogMessage.get(log))
    queue.put(messages.FinishedMessage.get("pass"))


def _exit_without_finished(queue, delay):
    queue.close()
    time.sleep(delay)
    os._exit(7)  # pylint: disable=protected-access


class InstrumentedRunnerMonitorTest(unittest.TestCase):
    def setUp(self):
        self.runner = AvocadoInstrumentedTestRunner()
        self.context = (
            multiprocessing.get_context("fork")
            if os.name != "nt"
            else multiprocessing.get_context()
        )
        self.process = None
        self.queue = self.context.SimpleQueue()
        self.addCleanup(self.runner._close_queue, self.queue)

    def start_process(self, target, *args, close_writer=True):
        self.process = self.context.Process(target=target, args=(self.queue, *args))
        self.process.start()
        self.addCleanup(self.runner._cleanup_process, self.process)
        if close_writer:
            self.runner._close_parent_queue_writer(self.queue)

    def monitor(self):
        def timeout(_signum, _frame):
            self.fail("Monitor timed out")

        if hasattr(signal, "SIGALRM"):
            previous = signal.signal(signal.SIGALRM, timeout)
            self.addCleanup(signal.signal, signal.SIGALRM, previous)
            signal.alarm(5)
            self.addCleanup(signal.alarm, 0)
        return list(self.runner._monitor(self.process, self.queue))

    def test_forwards_queued_result_after_child_exit(self):
        """The child can exit before the monitor reads its last log and result."""
        self.start_process(_put_logs_and_finish, ["last log"])
        self.process.join(5)
        self.assertFalse(self.process.is_alive())

        output = self.monitor()

        self.assertEqual(
            [item.get("log") for item in output if item.get("type") == "log"],
            [b"last log"],
        )
        self.assertEqual(output[-1]["result"], "pass")

    def test_dead_child_without_finished_becomes_error(self):
        """EOF can arrive just before the child's exit code is available."""
        self.start_process(_exit_without_finished, 0.05)

        output = self.monitor()

        self.assertEqual(output[-1]["status"], "finished")
        self.assertEqual(output[-1]["result"], "error")
        self.assertEqual(output[-1]["returncode"], 7)
        self.assertIn("without sending a finished message", output[-1]["fail_reason"])

    def test_dead_child_with_another_writer_open(self):
        """An inherited queue writer can prevent EOF after the child exits."""
        self.start_process(_exit_without_finished, 0, close_writer=False)

        output = self.monitor()

        self.assertEqual(output[-1]["result"], "error")
        self.assertEqual(output[-1]["returncode"], 7)

    def test_closed_queue_with_live_child_becomes_error(self):
        """A child can close its queue and hang during shutdown."""
        self.start_process(_exit_without_finished, 10)

        output = self.monitor()

        self.assertTrue(self.process.is_alive())
        self.assertEqual(output[-1]["result"], "error")
        self.assertEqual(output[-1]["fail_class"], "InstrumentedTestMessageQueueError")

    def test_early_sentinel_does_not_stop_queue_drain(self):
        """A forked child can close its sentinel before filling the pipe."""
        # A 1 MiB log can fill the queue pipe. If the parent waits for exit,
        # the child can deadlock waiting for the parent to read the log.
        log_size = 1024 * 1024
        # Delay the first write to give the parent time to patch the sentinel.
        self.start_process(_put_logs_and_finish, ["x" * log_size], 0.1)

        # The sentinel normally becomes readable when the child exits.
        # Closing a separate pipe's writer makes its reader report EOF
        # immediately while the real message queue stays open.
        reader, writer = self.context.Pipe(duplex=False)
        writer.close()

        # Patch the read-only Process.sentinel property on the class.
        # Give Popen the same file descriptor because a timed join() checks
        # Popen.sentinel directly and can block in waitpid() once it is ready.
        with reader, patch.object(
            type(self.process), "sentinel", reader.fileno()
        ), patch.object(self.process._popen, "sentinel", reader.fileno()):
            output = self.monitor()

        self.assertIn(log_size, [len(item["log"]) for item in output if "log" in item])
        self.assertEqual(output[-1]["result"], "pass")

    def test_drains_log_burst_without_one_message_per_poll_delay(self):
        """The monitor must drain a burst without sleeping between queued logs."""
        message_count = 500
        self.start_process(_put_logs_and_finish, ["log"] * message_count)

        output = self.monitor()

        logs = [item for item in output if item.get("type") == "log"]
        self.assertEqual(len(logs), message_count)
        self.assertEqual(output[-1]["result"], "pass")
