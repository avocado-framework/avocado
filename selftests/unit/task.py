import socket
import unittest
from unittest.mock import Mock, patch

from avocado.core.nrunner.runnable import Runnable
from avocado.core.nrunner.task import Task, TaskStatusService, json_dumps


class TaskStatusServiceTest(unittest.TestCase):
    def setUp(self):
        self.timeout = 1.25
        self.service = TaskStatusService("127.0.0.1:8888", timeout=self.timeout)
        self.status = {"id": "1-example", "status": "running"}
        self.data = (json_dumps(self.status) + "\n").encode("ascii")

    def test_post_sends_the_complete_framed_message(self):
        connection = Mock()
        self.service._connection = connection

        self.assertTrue(self.service.post(self.status))

        connection.sendall.assert_called_once_with(self.data)
        connection.send.assert_not_called()

    def test_post_reconnects_and_resends_after_connection_error(self):
        old_connection = Mock()
        old_connection.sendall.side_effect = BrokenPipeError("closed")
        new_connection = Mock()
        self.service._connection = old_connection

        def reconnect(retry=True):
            self.assertFalse(retry)
            self.service._connection = new_connection

        with patch.object(
            self.service, "_create_connection", side_effect=reconnect
        ) as create_connection:
            self.assertTrue(self.service.post(self.status))

        old_connection.close.assert_called_once_with()
        create_connection.assert_called_once_with(retry=False)
        new_connection.sendall.assert_called_once_with(self.data)

    def test_post_reports_failed_reconnect_and_forgets_connection(self):
        connection = Mock()
        connection.sendall.side_effect = ConnectionResetError("reset")
        self.service._connection = connection

        with patch.object(
            self.service,
            "_create_connection",
            side_effect=ConnectionRefusedError("refused"),
        ):
            self.assertFalse(self.service.post(self.status))

        self.assertIsNone(self.service._connection)
        connection.close.assert_called_once_with()

    def test_tcp_connection_uses_configured_timeout(self):
        connection = Mock()

        with patch(
            "avocado.core.nrunner.task.socket.create_connection",
            return_value=connection,
        ) as create_connection:
            self.service._create_connection(retry=False)

        create_connection.assert_called_once_with(
            ("127.0.0.1", 8888), timeout=self.timeout
        )
        self.assertIs(self.service.connection, connection)

    def test_unix_connection_uses_configured_timeout(self):
        self.service.uri = "/tmp/avocado-status.sock"
        connection = Mock()

        with patch("avocado.core.nrunner.task.socket.socket", return_value=connection):
            self.service._create_connection(retry=False)

        connection.settimeout.assert_called_once_with(self.timeout)
        connection.connect.assert_called_once_with("/tmp/avocado-status.sock")
        self.assertIs(self.service.connection, connection)


class TaskTest(unittest.TestCase):
    def test_post_delivers_complete_message(self):
        for reconnect, timeout in (
            (False, False),
            (True, False),
            (False, True),
            (True, True),
        ):
            with self.subTest(reconnect=reconnect, timeout=timeout):
                service = TaskStatusService("127.0.0.1:8888")
                sent = bytearray()
                connection = Mock()
                # A socket may accept only part of a send() buffer.
                connection.send.side_effect = (
                    lambda data, sent=sent: sent.extend(data[:1]) or 1
                )
                connection.sendall.side_effect = (
                    socket.timeout if timeout else sent.extend
                )
                service._connection = connection
                if reconnect:
                    old = Mock()
                    old.send.side_effect = old.sendall.side_effect = BrokenPipeError
                    service._connection = old

                with patch.object(
                    service,
                    "_create_connection",
                    side_effect=lambda retry=True, service=service, connection=connection: setattr(
                        service, "_connection", connection
                    ),
                ):
                    self.assertEqual(service.post({}), not timeout)

                connection.sendall.assert_called_with(b"{}\n")
                self.assertEqual(
                    connection.sendall.call_count, 2 if timeout and not reconnect else 1
                )
                self.assertEqual(sent, b"" if timeout else b"{}\n")

    def test_default_category(self):
        runnable = Runnable("noop", "noop_uri")
        task = Task(runnable, "task_id")
        self.assertEqual(task.category, "test")

    def test_set_category(self):
        runnable = Runnable("noop", "noop_uri")
        task = Task(runnable, "task_id", category="new_category")
        self.assertEqual(task.category, "new_category")
