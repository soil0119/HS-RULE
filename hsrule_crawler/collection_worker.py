"""Run queued official harvests in a worker with staging access only."""
import argparse
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Event
from time import monotonic

from filelock import FileLock

from .collection_jobs import CollectionJobs
from .harvest import Harvest, HarvestError, _write_json_atomic

POLL_INTERVAL = 2
HARVEST_SECONDS = 1800


def stage_candidate(harvest: Harvest, destination: Path):
    run = harvest.open_run()
    if run is None:
        raise HarvestError("Collection produced no run.")
    candidate = harvest.build_snapshot(run)
    _write_json_atomic(destination, candidate)
    counts = {key: candidate["counts"][key] for key in ("targets", "succeeded", "failed")}
    status = "succeeded" if candidate["complete"] else "partial"
    return status, {"run_id": candidate["run_id"], **counts}


def run_job(jobs: CollectionJobs, job_id: str, destination: Path, stopping: Event):
    try:
        with tempfile.TemporaryDirectory(prefix="hsrule-collection-") as directory:
            state_dir = Path(directory)
            command = [
                sys.executable, "-m", "hsrule_crawler.harvest", "--state-dir", directory,
                "run", "--no-publish",
            ]
            deadline = monotonic() + HARVEST_SECONDS
            with subprocess.Popen(command) as process:
                error = None
                try:
                    while process.poll() is None:
                        if stopping.wait(POLL_INTERVAL):
                            error = "interrupted"
                            break
                        if monotonic() >= deadline:
                            error = "timeout"
                            break
                        jobs.heartbeat()
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
            if error or process.returncode:
                jobs.complete(job_id, "failed", error=error or "collection_failed")
                return
            status, counts = stage_candidate(Harvest(state_dir), destination)
    except Exception as exc:
        print(f"Collection job failed: {type(exc).__name__}", file=sys.stderr)
        jobs.complete(job_id, "failed", error="collection_failed")
        return
    jobs.complete(job_id, status, **counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs-dir", required=True, type=Path)
    parser.add_argument("--staging-dir", required=True, type=Path)
    args = parser.parse_args()
    jobs = CollectionJobs(args.jobs_dir)
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    with FileLock(args.staging_dir / ".worker.lock", timeout=0):
        jobs.start_worker()
        try:
            while not stopping.is_set():
                job_id = jobs.claim()
                if job_id:
                    run_job(jobs, job_id, args.staging_dir / "candidate.json", stopping)
                else:
                    stopping.wait(POLL_INTERVAL)
        finally:
            jobs.heartbeat(online=False)


if __name__ == "__main__":
    main()
