import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from avocado.core.status.repo import StatusRepo
from avocado.core.status.server import StatusServer


class StatusServerTest(IsolatedAsyncioTestCase):
    async def test_callback_closes_client_on_eof_or_read_error(self):
        for error in (None, OSError("read failure")):
            with self.subTest(error=error):
                server = StatusServer("127.0.0.1:8888", StatusRepo("job"))
                reader = asyncio.StreamReader()
                if error is None:
                    reader.feed_eof()
                else:
                    reader.set_exception(error)
                writer = Mock(wait_closed=AsyncMock())

                await server.cb(reader, writer)

                writer.close.assert_called_once_with()
                writer.wait_closed.assert_awaited_once_with()
                self.assertNotIn(writer, server._connections)

    async def test_unterminated_finished_message_is_ignored_until_retried(self):
        repo = StatusRepo("job")
        server = StatusServer("127.0.0.1:8888", repo)
        finished = (
            b'{"id": "1-foo", "job_id": "job", "status": "finished", '
            b'"time": 2, "result": "pass"}'
        )
        reader = asyncio.StreamReader()
        reader.feed_data(
            b'{"id": "1-foo", "job_id": "job", "status": "started", '
            b'"time": 1, "output_dir": "/tmp"}\n' + finished
        )
        reader.feed_eof()
        await server.cb(reader, None)
        self.assertEqual(repo.get_task_status("1-foo"), "started")

        retry_reader = asyncio.StreamReader()
        retry_reader.feed_data(finished + b"\n")
        retry_reader.feed_eof()
        await server.cb(retry_reader, None)
        self.assertEqual(repo.get_finished_task_data("1-foo")["result"], "pass")

    async def test_callback_closes_client_on_processing_error(self):
        repo = Mock()
        repo.process_raw_message.side_effect = RuntimeError("unexpected failure")
        server = StatusServer("127.0.0.1:8888", repo)
        reader = asyncio.StreamReader()
        reader.feed_data(b"{}\n")
        reader.feed_eof()
        writer = Mock(wait_closed=AsyncMock())

        with self.assertRaises(RuntimeError):
            await server.cb(reader, writer)

        writer.close.assert_called_once_with()
        writer.wait_closed.assert_awaited_once_with()
        self.assertNotIn(writer, server._connections)

    async def test_close_closes_connected_clients_and_waits(self):
        for error in (None, ConnectionResetError("disconnected")):
            with self.subTest(error=error):
                server = StatusServer("127.0.0.1:8888", StatusRepo("job"))
                server._server_task = Mock(wait_closed=AsyncMock())
                reader = asyncio.StreamReader()
                writer = Mock(wait_closed=AsyncMock(side_effect=error))
                writer.close.side_effect = reader.feed_eof
                callback = asyncio.create_task(server.cb(reader, writer))
                await asyncio.sleep(0)

                server.close()
                await server.wait_closed()
                await callback

                server._server_task.close.assert_called_once_with()
                server._server_task.wait_closed.assert_awaited_once_with()
                writer.close.assert_called()
                writer.wait_closed.assert_awaited()
                self.assertNotIn(writer, server._connections)

    async def test_callback_after_listener_closed_closes_client(self):
        server = StatusServer("127.0.0.1:8888", StatusRepo("job"))
        # simulate listener shutdown before an accepted client's callback starts
        server._server_task = Mock()
        server._server_task.is_serving.return_value = False
        # an idle client would block readline() until closing it delivers EOF
        reader = asyncio.StreamReader()
        writer = Mock(wait_closed=AsyncMock())
        writer.close.side_effect = reader.feed_eof

        # start the delayed callback which must finish without waiting for input
        await asyncio.wait_for(server.cb(reader, writer), 0.5)

        # verify that the client was closed, awaited, and removed from tracking
        writer.close.assert_called_once_with()
        writer.wait_closed.assert_awaited_once_with()
        self.assertNotIn(writer, server._connections)

    def test_close_before_server_creation(self):
        StatusServer("127.0.0.1:8888", StatusRepo("job")).close()

    def test_close_tcp_server_does_not_unlink_uri(self):
        server = StatusServer("127.0.0.1:8888", StatusRepo("job"))
        server._server_task = Mock()
        with patch(
            "avocado.core.status.server.os.path.exists", return_value=True
        ), patch("avocado.core.status.server.os.unlink") as unlink:
            server.close()
        server._server_task.close.assert_called_once_with()
        unlink.assert_not_called()

    def test_close_tolerates_disappearing_unix_socket(self):
        server = StatusServer("/fake/status.sock", StatusRepo("job"))
        server._server_task = Mock()
        with patch(
            "avocado.core.status.server.os.path.exists", return_value=True
        ), patch(
            "avocado.core.status.server.os.unlink", side_effect=FileNotFoundError
        ) as unlink:
            server.close()
        server._server_task.close.assert_called_once_with()
        unlink.assert_called_once_with(server.uri)

    async def test_oversized_records_do_not_discard_following_message(self):
        repo = StatusRepo("job")
        server = StatusServer("127.0.0.1:8888", repo)
        reader = asyncio.StreamReader(limit=128)
        # the reader is preloaded with two 256-byte lines that exceed its 128-byte limit
        # followed by a valid finished message
        reader.feed_data(
            (b"x" * 256 + b"\n") * 2
            + b'{"id": "1-foo", "job_id": "job", "status": "finished", '
            b'"time": 1, "result": "pass"}\n'
        )
        # let the callback exit once it consumes the input
        reader.feed_eof()
        with self.assertLogs("avocado.core.status.server", level="ERROR"):
            await server.cb(reader, None)
        self.assertEqual(repo.get_latest_task_data("1-foo")["result"], "pass")

    async def test_read_error_is_logged(self):
        server = StatusServer("127.0.0.1:8888", StatusRepo("job"))
        reader = asyncio.StreamReader()
        reader.set_exception(OSError("read failure"))

        with self.assertLogs("avocado.core.status.server", level="WARNING"):
            await server.cb(reader, None)

    async def test_invalid_status_does_not_discard_following_message(self):
        for invalid_status in (
            b'{"status": "running"}\n',
            b'{"id": "1-foo", "job_id": "job", "status": "started", "time": 1}\n',
        ):
            with self.subTest(invalid_status=invalid_status):
                repo = StatusRepo("job")
                server = StatusServer("127.0.0.1:8888", repo)
                reader = asyncio.StreamReader()
                reader.feed_data(
                    invalid_status
                    + b'{"id": "1-foo", "job_id": "job", "status": "finished", '
                    b'"time": 2, "result": "pass"}\n'
                )
                reader.feed_eof()

                with self.assertLogs("avocado.core.status.server", level="ERROR"):
                    await server.cb(reader, None)

                self.assertEqual(repo.get_task_status("1-foo"), "finished")
                self.assertEqual(repo.get_latest_task_data("1-foo")["result"], "pass")
