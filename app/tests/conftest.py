import http.client
import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import server  # noqa: E402
from app.tutors import base as tutor_base  # noqa: E402

TESTS = Path(__file__).resolve().parent


class Client:
    def __init__(self, app, port, omp_log):
        self.app = app
        self.port = port
        self.omp_log = omp_log

    def request(self, method, path, body=None, *, headers=None):
        """-> (status, body bytes)"""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        connection.request(method, path, None if body is None else json.dumps(body), headers or {})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def get(self, path, **kwargs):
        status, data = self.request("GET", path, **kwargs)
        assert status == 200, (status, data)
        return json.loads(data)

    def post(self, path, body, **kwargs):
        status, data = self.request("POST", path, body, **kwargs)
        assert status == 200, (status, data)
        return json.loads(data)

    def sse(self, path, body):
        """-> [(event name, data)]"""
        status, data = self.request("POST", path, body)
        assert status == 200, (status, data)
        return self.events(data)

    @staticmethod
    def events(data):
        """Server-sent events bytes -> [(event name, data)]"""
        events = []
        for block in data.decode().split("\n\n"):
            fields = dict(line.split(": ", 1) for line in block.splitlines() if line and not line.startswith(":"))
            if fields:
                events.append((fields["event"], json.loads(fields["data"])))
        return events

    def omp_frames(self, kind=None):
        frames = [json.loads(line) for line in self.omp_log.read_text().splitlines()]
        return [frame for frame in frames if kind is None or frame.get("type") == kind]


@pytest.fixture
def client(tmp_path, monkeypatch):
    omp_log = tmp_path / "omp-frames.jsonl"
    omp_log.touch()
    monkeypatch.setenv("FAKE_OMP_LOG", str(omp_log))
    monkeypatch.setattr(tutor_base, "HEARTBEAT", 0.05)
    app = server.App(
        data_dir=tmp_path / "data",
        bank_build=TESTS / "fixtures" / "build",
        course_dir=TESTS / "fixtures" / "course",
        tutor="omp",
        tutor_cmd=(sys.executable, str(TESTS / "fakes" / "fake_omp.py")),
    )
    httpd = server.make_server(app, 0, ("box.example.ts.net:8251",))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield Client(app, httpd.server_address[1], omp_log)
    httpd.shutdown()
    httpd.server_close()
    app.close()


@pytest.fixture
def off_client(tmp_path, monkeypatch):
    """A server started with PRACTICE_TUTOR=off; starting any tutor fails the test."""

    def no_tutor(*args, **kwargs):
        raise AssertionError("a tutor was started with the tutor off")

    monkeypatch.setattr(server, "tutor_backend", no_tutor)
    monkeypatch.setattr(server.tutoring, "TutorPool", no_tutor)
    app = server.App(
        data_dir=tmp_path / "data",
        bank_build=TESTS / "fixtures" / "build",
        course_dir=TESTS / "fixtures" / "course",
        tutor=server.TUTOR_OFF,
    )
    httpd = server.make_server(app, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield Client(app, httpd.server_address[1], None)
    httpd.shutdown()
    httpd.server_close()
    app.close()
