# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
#
# See LICENSE for more details.
#
# Copyright: Red Hat Inc. 2019-2020
# Authors: Cleber Rosa <crosa@redhat.com>

"""
nrunner based implementation of job compliant runner
"""

import asyncio
import multiprocessing
import os
import platform
import random
import tempfile

from avocado.core.dispatcher import SpawnerDispatcher
from avocado.core.exceptions import JobError, JobFailFast
from avocado.core.messages import MessageHandler
from avocado.core.nrunner.runner import check_runnables_runner_requirements
from avocado.core.output import LOG_JOB
from avocado.core.plugin_interfaces import CLI, Init, SuiteRunner
from avocado.core.settings import settings
from avocado.core.status.repo import StatusRepo
from avocado.core.status.server import StatusServer
from avocado.core.task.runtime import RuntimeTaskGraph
from avocado.core.task.statemachine import TaskStateMachine, Worker

DEFAULT_SERVER_URI = "127.0.0.1:8888"


class RunnerInit(Init):

    name = "nrunner"
    description = "nrunner initialization"

    def initialize(self):
        section = "run"
        help_msg = "Shuffle the tasks to be executed"
        settings.register_option(
            section=section,
            key="shuffle",
            default=False,
            help_msg=help_msg,
            key_type=bool,
        )

        help_msg = (
            "If the status server should automatically choose "
            'a "status_server_listen" and "status_server_uri" '
            "configuration. Default is to auto configure a "
            "status server."
        )
        settings.register_option(
            section=section,
            key="status_server_auto",
            default=True,
            key_type=bool,
            help_msg=help_msg,
        )

        help_msg = (
            'URI where status server will listen on. Usually a "HOST:PORT" '
            'string. This is only effective if "status_server_auto" is disabled. '
            'If "status_server_uri" is not set, the value from "status_server_listen " '
            "will be used."
        )
        settings.register_option(
            section=section,
            key="status_server_listen",
            default=DEFAULT_SERVER_URI,
            metavar="HOST:PORT",
            help_msg=help_msg,
        )

        help_msg = (
            "URI for connecting to the status server, usually "
            'a "HOST:PORT" string. Use this if your status server '
            "is in another host, or different port. This is only "
            'effective if "status_server_auto" is disabled. '
            'If "status_server_listen" is not set, the value from "status_server_uri" '
            "will be used."
        )
        settings.register_option(
            section=section,
            key="status_server_uri",
            default=DEFAULT_SERVER_URI,
            metavar="HOST:PORT",
            help_msg=help_msg,
        )

        help_msg = (
            "Buffer size that status server uses.  This should "
            "generally not be a concern to most users, but "
            "it can be tuned in case a runner generates very large "
            "status messages, which is common if a test generates a "
            "lot of output. Default is 33554432 (32MiB)"
        )
        settings.register_option(
            section=section,
            key="status_server_buffer_size",
            key_type=int,
            default=2**25,
            help_msg=help_msg,
        )

        help_msg = (
            "Number of maximum number tasks running in parallel. You "
            "can disable parallel execution by setting this to 1. "
            "Defaults to the amount of CPUs on this machine."
        )
        settings.register_option(
            section=section,
            key="max_parallel_tasks",
            default=multiprocessing.cpu_count(),
            key_type=int,
            help_msg=help_msg,
        )

        help_msg = (
            "Spawn tasks in a specific spawner. Available spawners: "
            "'process' and 'podman'"
        )
        settings.register_option(
            section=section, key="spawner", default="process", help_msg=help_msg
        )

        help_msg = "The amount of time a test has to complete in seconds."
        settings.register_option(
            section="task.timeout",
            key="running",
            default=None,
            key_type=int,
            help_msg=help_msg,
        )


class RunnerCLI(CLI):

    name = "nrunner"
    description = 'nrunner command line options for "run"'

    def configure(self, parser):
        super().configure(parser)
        parser = parser.subcommands.choices.get("run", None)
        if parser is None:
            return

        parser = parser.add_argument_group("nrunner specific options")
        settings.add_argparser_to_option(
            namespace="run.shuffle",
            parser=parser,
            long_arg="--shuffle",
            action="store_true",
        )

        settings.add_argparser_to_option(
            namespace="run.status_server_auto",
            parser=parser,
            long_arg="--status-server-disable-auto",
            action="store_false",
        )

        settings.add_argparser_to_option(
            namespace="run.status_server_listen",
            parser=parser,
            long_arg="--status-server-listen",
            metavar="HOST_PORT",
        )

        settings.add_argparser_to_option(
            namespace="run.status_server_uri",
            parser=parser,
            long_arg="--status-server-uri",
            metavar="HOST_PORT",
        )

        settings.add_argparser_to_option(
            namespace="run.max_parallel_tasks",
            parser=parser,
            long_arg="--max-parallel-tasks",
            metavar="NUMBER_OF_TASKS",
        )

        settings.add_argparser_to_option(
            namespace="run.spawner",
            parser=parser,
            long_arg="--spawner",
            metavar="SPAWNER",
        )

    def run(self, config):
        pass


class Runner(SuiteRunner):

    name = "nrunner"
    description = "nrunner based implementation of job compliant runner"

    #: Message handlers perform synchronous result and log-file I/O. Limit
    #: their work per event-loop turn so status ingestion and worker timers
    #: are not starved by large message backlog.
    _STATUS_MESSAGES_PER_EVENT_LOOP_TURN = 64

    #: Maximum time in seconds to drain the status journal before finalizing
    #: results. If the timeout expires, log a warning and proceed.
    _STATUS_JOURNAL_DRAIN_TIMEOUT = 30.0

    def __init__(self):
        super().__init__()
        self.status_server_dir = None

    def _determine_status_server(self, test_suite, config_key):
        if test_suite.config.get("run.status_server_auto"):
            # no UNIX domain sockets on Windows
            if platform.system() != "Windows":
                if self.status_server_dir is None:
                    self.status_server_dir = tempfile.TemporaryDirectory(
                        prefix="avocado_"
                    )
                return os.path.join(self.status_server_dir.name, ".status_server.sock")
        return test_suite.config.get(config_key)

    def _sync_status_server_urls(self, config):
        server_listen = config.get("run.status_server_listen")
        server_uri = config.get("run.status_server_uri")
        if not config.get("run.status_server_auto"):
            if (
                server_uri is not DEFAULT_SERVER_URI
                and server_listen is DEFAULT_SERVER_URI
            ):
                config["run.status_server_listen"] = server_uri
            if (
                server_uri is DEFAULT_SERVER_URI
                and server_listen is not DEFAULT_SERVER_URI
            ):
                config["run.status_server_uri"] = server_listen

    def _create_status_server(self, test_suite, job):
        self._sync_status_server_urls(test_suite.config)
        listen = self._determine_status_server(test_suite, "run.status_server_listen")
        # pylint: disable=W0201
        self.status_repo = StatusRepo(job.unique_id)
        # pylint: disable=W0201
        self.status_server = StatusServer(listen, self.status_repo)

    async def _update_status(self, job):
        message_handler = MessageHandler()
        messages_this_turn = 0
        while True:
            try:
                (_, task_id, _, index) = self.status_repo.status_journal_summary_pop()

            except IndexError:
                messages_this_turn = 0
                await asyncio.sleep(0.05)
                continue

            message = self.status_repo.get_task_data(task_id, index)
            task = self.tsm.tasks_by_id.get(task_id)
            message_handler.process_message(message, task, job)

            messages_this_turn += 1
            if messages_this_turn >= self._STATUS_MESSAGES_PER_EVENT_LOOP_TURN:
                messages_this_turn = 0
                await asyncio.sleep(0)

    async def _wait_for_status_journal(self):
        """Give the updater a bounded opportunity to present queued messages."""
        updater = self.status_updater_task

        async def wait_until_empty():
            while self.status_repo.status_journal_size and not updater.done():
                await asyncio.sleep(0.01)

        try:
            await asyncio.wait_for(
                wait_until_empty(), self._STATUS_JOURNAL_DRAIN_TIMEOUT
            )
        except asyncio.TimeoutError:
            LOG_JOB.warning(
                "Status journal still contains %d message(s) after %.1f seconds; "
                "result collection may be incomplete",
                self.status_repo.status_journal_size,
                self._STATUS_JOURNAL_DRAIN_TIMEOUT,
            )

        # The updater may have failed while processing the last message.
        if updater.done() and not updater.cancelled():
            updater.result()

    async def _shutdown_status_server(self, job):
        async def cancel_task(task):
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        try:
            try:
                await self._wait_for_status_journal()
            finally:
                # Stop updates before end_tests() counts missing tests as skipped.
                await cancel_task(self.status_updater_task)
                job.result.end_tests()
        finally:
            # Wake the status server before waiting for its serve_forever task.
            self.status_server.close()
            await self.status_server.wait_closed()
            await cancel_task(self.status_server_task)
            if self.status_server_dir is not None:
                self.status_server_dir.cleanup()

    @staticmethod
    def _abort_if_missing_runners(runnables):
        if runnables:
            missing_kinds = set([runnable.kind for runnable in runnables])
            msg = (
                f"Could not find runners for runnable(s) of kind(s): "
                f"{', '.join(missing_kinds)}"
            )
            raise JobError(msg)

    def run_suite(self, job, test_suite):
        summary = set()

        if not test_suite.enabled:
            job.interrupted_reason = f"Suite {test_suite.name} is disabled."
            return summary

        spawner_name = test_suite.config.get("run.spawner")
        spawner = SpawnerDispatcher(test_suite.config, job)[spawner_name].obj
        if not spawner.is_operational():
            suite_name = f" {test_suite.name}" if test_suite.name else ""
            msg = f'Spawner "{spawner_name}" is not operational, aborting execution of suite {suite_name}. Please check the logs for more information.'
            LOG_JOB.error(msg)
            job.interrupted_reason = msg
            summary.add("INTERRUPTED")
            return summary

        test_suite.tests, missing_requirements = check_runnables_runner_requirements(
            test_suite.tests
        )

        self._abort_if_missing_runners(missing_requirements)

        resume_start_index = getattr(test_suite, "resume_start_index", 0)
        job.result.tests_total = len(test_suite.tests) + resume_start_index

        self._create_status_server(test_suite, job)

        graph = RuntimeTaskGraph(
            test_suite.tests,
            test_suite.name,
            self._determine_status_server(test_suite, "run.status_server_uri"),
            job.unique_id,
            job.test_results_path,
            test_suite.config,
            index_offset=resume_start_index,
        )
        # pylint: disable=W0201
        self.runtime_tasks = graph.get_tasks_in_topological_order()

        # Start the status server
        asyncio.set_event_loop(asyncio.new_event_loop())
        # Store task reference for proper cleanup
        loop = asyncio.get_event_loop()
        self.status_server_task = loop.create_task(self.status_server.serve_forever())

        if test_suite.config.get("run.shuffle"):
            random.shuffle(self.runtime_tasks)
        test_ids = [
            rt.task.identifier
            for rt in self.runtime_tasks
            if rt.task.category == "test"
        ]
        self.tsm = TaskStateMachine(self.runtime_tasks, self.status_repo)
        max_running = min(
            test_suite.config.get("run.max_parallel_tasks"), len(self.runtime_tasks)
        )
        timeout = test_suite.config.get("task.timeout.running")
        failfast = test_suite.config.get("run.failfast")
        workers = [
            Worker(
                state_machine=self.tsm,
                spawner=spawner,
                max_running=max_running,
                task_timeout=timeout,
                failfast=failfast,
            ).run()
            for _ in range(max_running)
        ]
        # Store task reference for proper cleanup
        self.status_updater_task = loop.create_task(self._update_status(job))
        loop = asyncio.get_event_loop()
        try:
            try:
                loop.run_until_complete(
                    asyncio.wait_for(
                        asyncio.shield(asyncio.gather(*workers)), job.timeout or None
                    )
                )
            except asyncio.TimeoutError:
                terminate_worker = Worker(
                    state_machine=self.tsm,
                    spawner=spawner,
                    max_running=max_running,
                    task_timeout=timeout,
                    failfast=failfast,
                )
                loop.run_until_complete(
                    asyncio.wait_for(terminate_worker.terminate_tasks_timeout(), None)
                )
                raise
            except KeyboardInterrupt:
                terminate_worker = Worker(
                    state_machine=self.tsm,
                    spawner=spawner,
                    max_running=max_running,
                    task_timeout=timeout,
                    failfast=failfast,
                )
                loop.run_until_complete(
                    asyncio.wait_for(
                        terminate_worker.terminate_tasks_interrupted(), None
                    )
                )
                raise
        except (KeyboardInterrupt, asyncio.TimeoutError, JobFailFast) as ex:
            LOG_JOB.info(str(ex))
            job.interrupted_reason = str(ex)
            summary.add("INTERRUPTED")

        # A worker can finish as soon as its terminal message reaches the
        # repository, while inclusion of that message and earlier logs may
        # still be queued. Drain that known work before finalizing results.
        loop.run_until_complete(self._shutdown_status_server(job))

        # Update the overall summary with found test statuses, which will
        # determine the Avocado command line exit status
        summary.update(
            [
                status.upper()
                for status in self.status_repo.get_result_set_for_tasks(test_ids)
            ]
        )
        return summary
