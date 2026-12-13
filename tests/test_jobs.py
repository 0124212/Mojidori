import time

import pytest

import paths


def _wait_until(check, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_job_runs_files_and_archives_originals(jobs, queue_file):
    files = [queue_file("a.wav"), queue_file("broken.wav"), queue_file("c.wav")]
    assert jobs.start(files, {"provider": "fast", "model_name": "small"})
    jobs.wait(5)
    snap = jobs.snapshot()
    assert snap["running"] is False and snap["overall"] == 1.0
    assert [f["status"] for f in snap["files"]] == ["done", "failed", "done"]
    assert "no audio track" in snap["files"][1]["error"]
    assert snap["files"][0]["transcript"] == "a"
    assert not files[0].exists() and (paths.ARCHIVE_DIR / "Unknown" / "a.wav").exists()
    assert files[1].exists(), "a file that failed stays in the queue"
    assert any("1 failed" in line for line in snap["log"])


def test_second_start_is_refused_while_running(jobs, queue_file):
    assert jobs.start([queue_file("slow.wav")], {})
    assert jobs.start([queue_file("b.wav")], {}) is None
    assert jobs.snapshot()["total"] == 1


def test_cancel_stops_the_job_and_keeps_the_files(jobs, queue_file):
    files = [queue_file("slow.wav"), queue_file("z.wav")]
    jobs.start(files, {})
    assert _wait_until(lambda: jobs.snapshot()["stage"] == "transcribing")
    snap = jobs.snapshot()
    assert snap["current"] == 0 and 0 < snap["overall"] < 0.5
    assert jobs.cancel() is True
    jobs.wait(5)
    snap = jobs.snapshot()
    assert snap["running"] is False and snap["cancelling"] is False
    assert [f["status"] for f in snap["files"]] == ["cancelled", "cancelled"]
    assert all(f.exists() for f in files)
    assert jobs.cancel() is False


def test_overall_progress_weighs_files_by_length(jobs, queue_file):
    files = [queue_file("a.wav"), queue_file("slow.wav")]
    jobs.start(files, {}, durations=[60.0, 540.0])
    assert _wait_until(lambda: jobs.snapshot()["current"] == 1
                       and jobs.snapshot()["stage"] == "transcribing")
    # the short file is done (10%) and the long one is half transcribed
    assert jobs.snapshot()["overall"] == pytest.approx(0.1 + 0.9 * 0.53, abs=0.01)


def test_overall_progress_without_lengths_counts_files_equally(jobs, queue_file):
    files = [queue_file("a.wav"), queue_file("slow.wav")]
    jobs.start(files, {}, durations=[None, None])
    assert _wait_until(lambda: jobs.snapshot()["current"] == 1
                       and jobs.snapshot()["stage"] == "transcribing")
    assert jobs.snapshot()["overall"] == pytest.approx(0.5 + 0.5 * 0.53, abs=0.01)


def test_log_can_be_read_incrementally(jobs, queue_file):
    jobs.start([queue_file("a.wav")], {})
    jobs.wait(5)
    first = jobs.snapshot(0)
    assert first["log"] and first["log_from"] == 0
    assert first["log_next"] == len(first["log"])
    again = jobs.snapshot(first["log_next"])
    assert again["log"] == [] and again["log_next"] == first["log_next"]


def test_live_words_accumulate_as_phrases_arrive(jobs, queue_file):
    jobs.start([queue_file("slow.wav")], {})
    assert _wait_until(lambda: jobs.snapshot()["live"] == "Hello there, world.")
    jobs._set_status("transcribing", 0.8, "00:00:08 of 00:00:10", "Ask what you can do.")
    assert jobs.snapshot()["live"] == "Hello there, world. Ask what you can do."
    jobs.cancel()
    jobs.wait(5)


def test_snapshot_hides_internal_fields(jobs, queue_file):
    jobs.start([queue_file("a.wav")], {})
    jobs.wait(5)
    assert not [k for k in jobs.snapshot() if k.startswith("_")]
