import json
import shlex
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

from avocado.utils import process
from selftests.utils import BASEDIR

RUNNER = f"{sys.executable} -m avocado.plugins.runners.asset"


class RunnableRun(unittest.TestCase):
    def _serve_asset(self):
        tmpdir = tempfile.TemporaryDirectory(prefix="avocado_runner_asset_")
        self.addCleanup(tmpdir.cleanup)
        asset_file = Path(tmpdir.name, "asset.txt")
        asset_file.write_bytes(b"Asset runner test fixture\n")

        handler = partial(SimpleHTTPRequestHandler, directory=tmpdir.name)
        server = HTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return asset_file, f"http://127.0.0.1:{server.server_port}/{asset_file.name}"

    def _assert_fetched(self, res):
        self.assertIn(b"'status': 'started'", res.stdout)
        self.assertIn(b"'status': 'finished'", res.stdout)
        self.assertIn(b"'time': ", res.stdout)
        self.assertIn(b"'log': b'File fetched at", res.stdout, res.stderr_text)
        self.assertIn(b"'result': 'pass'", res.stdout, res.stderr_text)
        self.assertEqual(res.exit_status, 0)

    def test_no_kwargs(self):
        res = process.run(f"{RUNNER} runnable-run -k asset", ignore_status=True)
        self.assertIn(b"'status': 'started'", res.stdout)
        self.assertIn(b"'status': 'finished'", res.stdout)
        self.assertIn(b"At least name should be passed as kwargs", res.stdout)
        self.assertIn(b"'time': ", res.stdout)
        self.assertEqual(res.exit_status, 0)

    def test_fetch(self):
        asset_file, location = self._serve_asset()
        res = process.run(
            f"{RUNNER} runnable-run -k asset "
            f"name={asset_file.name} locations={location}",
            ignore_status=True,
            timeout=30,
            env={"no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"},
        )
        self._assert_fetched(res)

    def test_recipe(self):
        asset_file, location = self._serve_asset()
        example = Path(
            BASEDIR, "examples", "nrunner", "recipes", "runnable", "asset.json"
        )
        # The example uses port 18080. Use this server's assigned port
        # so parallel tests can fetch assets without sharing a port.
        data = json.loads(example.read_text(encoding="utf-8"))
        data["kwargs"]["locations"] = location

        # The runner needs a recipe file. Save a copy beside the asset so
        # both are cleaned up together and the example stays unchanged.
        recipe = asset_file.parent / example.name
        recipe.write_text(json.dumps(data), encoding="utf-8")
        cmd = f"{RUNNER} runnable-run-recipe {shlex.quote(str(recipe))}"
        res = process.run(
            cmd,
            ignore_status=True,
            timeout=30,
            env={"no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"},
        )
        self._assert_fetched(res)


class TaskRun(unittest.TestCase):
    def test_no_kwargs(self):
        res = process.run(
            f"{RUNNER} task-run -i XXXreq-pacXXX -k asset", ignore_status=True
        )
        self.assertIn(b"'status': 'finished'", res.stdout)
        self.assertIn(b"'result': 'error'", res.stdout)
        self.assertIn(b"'id': 'XXXreq-pacXXX'", res.stdout)
        self.assertEqual(res.exit_status, 0)


if __name__ == "__main__":
    unittest.main()
