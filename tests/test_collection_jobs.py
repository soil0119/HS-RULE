import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from test_web_auth import KEY, PASSWORD
from test_harvest import FakeClient, Script, TODAY

PATH = "/admin/collection/jobs"


class CollectionJobTests(unittest.TestCase):
    def setUp(self):
        from hsrule_web.settings import Settings
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = Settings(admin_id="test-admin", admin_pw=PASSWORD, secret_key=KEY,
                                 allowed_hosts=("testserver",))

    @property
    def client(self):
        if not hasattr(self, "_client"):
            self._client = self.client_for(replace(self.settings, collection_jobs_dir=self.directory))
        return self._client

    def client_for(self, settings):
        from server import create_app

        return self.enterContext(TestClient(create_app(settings)))

    def auth(self, client=None):
        token = (client or self.client).post("/login", json={"username": "test-admin", "password": PASSWORD}).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def test_lookup_and_enqueue_require_administrator_even_when_worker_is_unconfigured(self):
        client = self.client_for(self.settings)
        self.assertEqual(client.get(PATH).status_code, 401)
        self.assertEqual(client.post(PATH).status_code, 401)

    def test_enqueue_requires_live_worker(self):
        headers = self.auth()
        self.assertEqual(self.client.get(PATH, headers=headers).json(), {"worker_online": False, "latest": None})
        unavailable = self.client.post(PATH, headers=headers)
        self.assertEqual((unavailable.status_code, unavailable.json()["code"]), (503, "collection_worker_offline"))
        self.assertEqual(self.client.get(PATH, headers=headers).json()["latest"], None)

    def test_parallel_requests_enqueue_one_job_and_preserve_its_result(self):
        from hsrule_crawler.collection_jobs import CollectionJobs

        worker = CollectionJobs(self.directory)
        worker.start_worker()
        headers = self.auth()
        with ThreadPoolExecutor(max_workers=4) as executor:
            responses = list(executor.map(lambda _: self.client.post(PATH, headers=headers), range(4)))
        self.assertEqual(sorted(response.status_code for response in responses), [202, 409, 409, 409])
        queued = next(response.json()["latest"] for response in responses if response.status_code == 202)
        self.assertEqual(queued["status"], "queued")
        self.assertEqual(worker.claim(), queued["id"])
        self.assertEqual(self.client.get(PATH, headers=headers).json()["latest"]["status"], "running")
        self.assertEqual(self.client.post(PATH, headers=headers).status_code, 409)
        worker.complete(queued["id"], "partial", run_id="test-stage", succeeded=12, failed=2, targets=14)
        again = self.client_for(replace(self.settings, collection_jobs_dir=self.directory))
        record = again.get(PATH, headers=self.auth(again)).json()["latest"]
        self.assertEqual((record["id"], record["status"], record["run_id"], record["succeeded"], record["failed"], record["targets"]),
                         (queued["id"], "partial", "test-stage", 12, 2, 14))
        self.assertIsNotNone(record["finished_at"])

    def test_worker_restart_records_interrupted_run(self):
        from hsrule_crawler.collection_jobs import CollectionJobs

        worker = CollectionJobs(self.directory)
        worker.start_worker()
        headers = self.auth()
        record = self.client.post(PATH, headers=headers).json()["latest"]
        self.assertEqual(worker.claim(), record["id"])
        CollectionJobs(self.directory).start_worker()
        result = self.client.get(PATH, headers=headers).json()["latest"]
        self.assertEqual((result["id"], result["status"], result["error"]), (record["id"], "failed", "interrupted"))
        self.assertEqual(self.client.post(PATH, headers=headers).status_code, 202)

    def test_partial_collection_is_staged_with_counts_without_publish(self):
        from hsrule_crawler.client import FetchError
        from hsrule_crawler.harvest import Harvest

        harvest = Harvest(self.directory / "harvest", FakeClient())
        run = harvest.start(TODAY)
        with patch("hsrule_crawler.harvest.build_regulation", Script(s20=[FetchError("fixture unavailable")])):
            self.assertTrue(harvest.collect(run)["finished"])

        from hsrule_crawler.collection_worker import stage_candidate

        destination = self.directory / "staging" / "candidate.json"
        status, counts = stage_candidate(harvest, destination)
        candidate = json.loads(destination.read_text())
        self.assertEqual((status, counts), ("partial", {"run_id": run.name, "targets": 4, "succeeded": 3, "failed": 1}))
        self.assertFalse(candidate["complete"])
        self.assertFalse(harvest.latest_path.exists())
        self.assertFalse(harvest.snapshot_path(run).exists())
