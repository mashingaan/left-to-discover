import json
from threading import Event

import pytest
import requests

from ltd import contributor
from ltd.client import CoordinatorError


@pytest.mark.parametrize("upload_committed", (True, False))
def test_contribution_resumes_the_same_evidence_after_failed_upload(tmp_path, monkeypatch, upload_committed):
    task_id = "c" * 32
    receipt = {"id": "d" * 32, "state": "queued"}
    renewed = Event()
    calls = []
    uploads = []
    analyses = []
    lease = False
    committed = False

    class Coordinator:
        url = "https://observatory.example"

        def at(self, method, path, body=None, **kwargs):
            nonlocal lease, committed
            operation = path.rsplit("/", 1)[-1]
            calls.append(operation)
            if operation == "next":
                assert kwargs["params"] == {"queue": "replication", "variant": "periodic"}
                return {"task": {"id": task_id}}
            if operation == "claim":
                lease = True
                return {"id": task_id, "queue": "replication"}
            if operation == "heartbeat":
                assert lease
                if calls.count("heartbeat") == 2:
                    renewed.set()
                return {}
            if operation == "release":
                if committed:
                    raise CoordinatorError(409, "No active lease")
                lease = False
                return {"state": "open"}
            assert operation == "submit"
            uploads.append(body)
            if len(uploads) == 1:
                committed = upload_committed
                raise requests.ReadTimeout("Connection lost during upload")
            if committed:
                return receipt
            if not lease:
                raise CoordinatorError(409, "No active lease")
            committed = True
            return receipt

    def analyze(task, cache, destination):
        assert task["id"] == task_id
        assert renewed.wait(5), "lease must be renewed during analysis"
        analyses.append(task["id"])
        destination.mkdir()
        report = {"task_id": task_id, "program": "periodic"}
        (destination / "report.json").write_text(json.dumps(report), encoding="utf-8")
        (destination / "lightcurve.csv").write_bytes(b"btjd,normalized_flux,error,sector\n")

    monkeypatch.setattr(contributor, "HEARTBEAT_SECONDS", 0.01)
    monkeypatch.setattr(contributor, "analyze", analyze)
    profile = tmp_path / "runs"
    cache = tmp_path / "fits"
    client = Coordinator()
    with pytest.raises(requests.ReadTimeout):
        contributor.contribute(client, profile, cache, queue="replication", variant="periodic")
    assert calls.count("release") == 1
    response = contributor.contribute(client, profile, cache, task_id)
    assert analyses == [task_id]
    assert (profile / task_id / "evidence" / "report.json").is_file()
    assert all(payload == uploads[0] for payload in uploads)
    assert calls.count("claim") == (1 if upload_committed else 2)
    assert response["submission"] == receipt
    assert response["result_url"] == client.url + "/results/" + receipt["id"]


def test_conflicting_local_runs_release_the_lock_on_exit(tmp_path):
    path = tmp_path / "assignment" / "run.lock"
    with contributor.task_lock(path):
        with pytest.raises(ValueError, match="already processing"), contributor.task_lock(path):
            pytest.fail("A second process entered the same local assignment")
    with contributor.task_lock(path):
        assert path.is_file()
