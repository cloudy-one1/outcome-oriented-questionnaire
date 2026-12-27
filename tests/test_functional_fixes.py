"""Regression tests with local data, never a live questionnaire."""
import csv
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src import cli, config, config_io, reverse_fill
from src.history import SubmissionHistory
from webui.__main__ import build_service
from webui.api import Api
from webui.session import Availability, RunSession, SessionPaths, ValidationError


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(config, "WEIGHT_CONFIG", {})
    driver = MagicMock()
    monkeypatch.setattr("src.browser.create_driver", driver)
    monkeypatch.setattr("src.utils.human_pause", lambda *a, **kw: None)
    yield driver
    reverse_fill.end_replay()


def console(root):
    s = RunSession(paths=SessionPaths(str(root)), availability=Availability(config_io=True))
    s.url = "https://example.invalid/form"
    return Api(s, build_service(s))


def question(n, title):
    return dict(q=n, type="single", choices=[1, 2], title=title)


def test_real_download_import_and_reorder(tmp_path):
    a, b = console(tmp_path), console(tmp_path)
    a.service.on_questions_detected([question(1, "是否拥有私家车")])
    a.session.set_weight_texts({1: "0.12345678,0.87654322"})
    body = a.post_config_export(b"{}", {}).body
    path = tmp_path / "export.json"
    path.write_bytes(body)
    expected = [0.12345678, 0.87654322]
    assert config_io.load_weight_config(str(path))[0][1]["weights"] == expected
    b.post_config_import(json.dumps({"content": body.decode()}).encode(), {})
    assert b.service.current_config_for_export()[1]["weights"] == expected
    b.service._run_batch = MagicMock()
    with pytest.raises(ValidationError):
        b.service.start_run()
    b.service.on_questions_detected([question(1, "参加社团"), question(2, "是否拥有私家车")])
    b.service.start_run()
    assert b.service.wait_for_run(3)
    actual = b.service._run_batch.call_args.kwargs["weight_config"]
    assert actual[1]["weights"] != expected
    assert actual[2]["weights"] == expected


def test_conflicting_file_and_legacy(tmp_path):
    p = tmp_path / "legacy.json"
    entry = {"1": {"type": "single", "weights": [1, 2]}}
    p.write_text(json.dumps({"questions": entry}))
    assert config_io.load_weight_config(str(p))[0][1] == entry["1"]
    for doc in ({}, {"questions": entry, "config": {}}):
        p.write_text(json.dumps(doc))
        with pytest.raises(ValueError):
            config_io.load_weight_config(str(p))


def test_zero_budget_never_opens_browser(tmp_path, isolate, monkeypatch):
    monkeypatch.setattr("src.pipeline.run_one_submission", MagicMock(return_value="failed"))
    with SubmissionHistory(str(tmp_path / "run.db")) as db:
        rid = db.start_run("local", 3, "edge", False)
        result = cli.run_batch("local", 3, history_db=db, resume_run_id=rid,
                               target_success=True, max_attempts=4, resume_done=1, resume_fail=3)
        assert result == (1, 3)
        isolate.assert_not_called()


def test_web_target_budget(tmp_path, monkeypatch):
    a = console(tmp_path)
    a.session.count = 3
    a.session.quota = True
    run = MagicMock(side_effect=["failed", "success", "success", "success"])
    monkeypatch.setattr("src.pipeline.run_one_submission", run)
    a.service.start_run()
    assert a.service.wait_for_run(3)
    assert (run.call_count, a.session.success_count) == (4, 3)


def test_replay_retries_source_row():
    q = reverse_fill.ReplayQueue([{"x": "A"}, {"x": "B"}])
    assert q.peek(1) == q.peek(2) == {"x": "A"}
    q.mark_consumed(2)
    assert q.peek(3) == {"x": "B"}


def test_status_export_per_run(tmp_path):
    with SubmissionHistory(str(tmp_path / "history.db")) as db:
        for status in ("failed", "success"):
            rid = db.start_run("local", 3, "edge", False)
            db.record_answer(rid, 1, 1, "single", [1])
            db.record_submission_result(rid, 1, status)
        db.record_answer(rid, 2, 1, "single", [2])
        db.record_answer(rid, 3, 1, "single", [2])
        db.record_submission_result(rid, 3, "unknown")
        assert [r["final_status"] for r in db.export_answers()] == [
            "failed", "success", "unrecorded", "unknown"]
        assert len(db.export_answers(run_id=rid, success_only=True)) == 1


def create_table(tmp_path, suffix):
    source = tmp_path / ("table" + suffix)
    if suffix == ".xlsx":
        book = pytest.importorskip("openpyxl").Workbook()
        for value in ("1、状态", 1, 2):
            book.active.append([value])
        book.save(source)
    else:
        source.write_text("1、状态\n1\n2\n", encoding="utf8")
    return source


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_replay_across_batch_restart(tmp_path, monkeypatch, suffix):
    source = create_table(tmp_path, suffix)
    path = str(tmp_path / "restart.db")
    seen = []
    statuses = iter(["failed", "success", "success"])

    def one(*args, submission_index, **kwargs):
        result = reverse_fill.answer_for_question(question(1, "状态"), submission_index)
        assert result
        seen.append(result["selected"][0])
        return next(statuses)

    monkeypatch.setattr("src.pipeline.run_one_submission", one)
    reverse_fill.begin_replay(str(source))
    with SubmissionHistory(path) as db:
        assert cli.run_batch("local", 3, history_db=db, stop_check=lambda: len(seen) == 2) == (1, 1)
        rid = db.query_runs()[0]["id"]
        assert db.replay_progress(rid)["consumed"] == 1
        assert db.run_limits(rid)["max_attempts"] == 3
        assert db.submission_statuses(rid) == {1: "failed", 2: "success"}
    reverse_fill.end_replay()
    reverse_fill.begin_replay(str(source))
    with SubmissionHistory(path) as db:
        assert cli.run_batch("local", 3, history_db=db, resume_run_id=rid,
                             resume_done=1, resume_fail=1) == (2, 1)
        assert db.replay_progress(rid)["consumed"] == 2
        assert seen == [1, 1, 2]


def test_crash_or_unknown_blocks_replay(tmp_path, isolate):
    source = tmp_path / "table.csv"
    source.write_text("1、状态\n1\n2\n", encoding="utf8")
    reverse_fill.begin_replay(str(source))
    with SubmissionHistory(str(tmp_path / "crash.db")) as db:
        rid = db.start_run("local", 2, "edge", False)
        db.start_replay(rid, reverse_fill.file_digest())
        db.reserve_row(rid, 1, 1)
        for status in ("pending", "unknown"):
            if status == "unknown":
                db.finish_replay(rid, 1, "unknown", "{}")
            with pytest.raises(reverse_fill.ReplayBlocked, match="待核对"):
                cli.run_batch("local", 2, history_db=db, resume_run_id=rid)
        source.write_text("1、状态\n2\n1\n", encoding="utf8")
        reverse_fill.begin_replay(str(source))
        with pytest.raises(reverse_fill.ReplayBlocked, match="文件内容变化"):
            cli.run_batch("local", 2, history_db=db, resume_run_id=rid)
        isolate.assert_not_called()


def test_schema_upgrade_reopen_and_cascade(tmp_path):
    path = str(tmp_path / "upgrade.db")
    with SubmissionHistory(path) as db:
        rid = db.start_run("local", 1, "edge", False)
        db.record_answer(rid, 1, 1, "single", [1])
        db._conn.executescript("DROP TABLE replay_attempts; DROP TABLE replay_progress;"
                               "DROP TABLE run_limits; PRAGMA user_version=4;")
    with SubmissionHistory(path) as db:
        assert db._conn.execute("PRAGMA user_version").fetchone()[0] == 7
        assert db.export_answers()[0]["final_status"] == "unrecorded"
        db.save_limits(rid, "attempts", 1, True)
        db.start_replay(rid, "example")
        db.reserve_row(rid, 1, 1)
        db.finish_replay(rid, 1, "success", "{}")
        db._conn.execute("PRAGMA user_version=5")
    with SubmissionHistory(path) as db:
        assert len(db.export_answers()) == 1
        assert db.export_answers()[0]["answer_source"] == "manual_unverified"
        assert db.replay_progress(rid)["consumed"] == 1
        db._conn.execute("DELETE FROM runs WHERE id=?", (rid,))
        assert not db.run_limits(rid) and not db.replay_progress(rid)
        assert not db._conn.execute("SELECT * FROM replay_attempts").fetchall()


def test_ambiguous_title_or_option_swap_blocks_start(tmp_path, isolate):
    api = console(tmp_path)
    q = dict(question(1, "问题"), choice_labels=["甲", "乙"])
    api.service.on_questions_detected([q])
    api.session.set_weight_texts({1: "1,0"})
    data = api.post_config_export(b"{}", {}).body.decode()
    api.post_config_import(json.dumps({"content": data}).encode(), {})
    for changed in ([q, dict(q, q=2)], [dict(q, choice_labels=["乙", "甲"])]):
        api.service.on_questions_detected(changed)
        with pytest.raises(ValidationError, match="匹配"):
            api.service.start_run()
    isolate.assert_not_called()


def test_plan_waits_for_full_structure(monkeypatch):
    from src import plan
    monkeypatch.setattr(config, "WEIGHT_CONFIG", {
        i: dict(dimension="d", type="single") for i in (1, 2, 3)})
    questions = [question(i, str(i)) for i in (1, 2, 3)]
    plan.configure(0.8, 50)
    try:
        assert "待确认" in plan.ensure_plan(questions[:2])[0]
        assert not plan.ready()
        assert "条件分支" in plan.ensure_plan([*questions[:2], dict(questions[2], conditional=True)])[0]
        assert not plan.ready()
        assert plan.ensure_plan(questions)
        assert plan.ready() and not plan.ensure_plan(questions)
    finally:
        plan.end_session()


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_cli_replay_restarts_in_another_process(tmp_path, suffix):
    source = create_table(tmp_path, suffix)
    path = str(tmp_path / "restart.db")
    script = """
import sys
from unittest.mock import patch
from src import cli, reverse_fill

def simulated(*args, submission_index, **kwargs):
    question = dict(q=1, type='single', choices=[1, 2], title='状态')
    answer = reverse_fill.answer_for_question(question, submission_index)
    print('SOURCE=' + str(answer['selected'][0]))
    return 'success'

pause = KeyboardInterrupt if '--resume' not in sys.argv else None
with patch('src.browser.create_driver'), patch('src.pipeline.run_one_submission', simulated), \
        patch('src.utils.human_pause', side_effect=pause):
    cli.main(sys.argv[1:])
"""
    cmd = [sys.executable, "-B", "-X", "utf8", "-c", script, "-u", "https://example.invalid/test",
           "-H", path, "--replay-file", str(source)]
    for options, expected, row in [(["-n", "2"], 1, "1"), (["--resume"], 0, "2")]:
        proc = subprocess.run(cmd + options, cwd=Path(__file__).resolve().parents[1],
                              capture_output=True, encoding="utf8", timeout=30)
        assert proc.returncode == expected, proc.stdout + proc.stderr
        assert [s for s in proc.stdout.splitlines() if s.startswith("SOURCE=")] == ["SOURCE=" + row]
    with SubmissionHistory(path) as db:
        run, = db.query_runs()
        assert db.replay_progress(run["id"])["consumed"] == 2


def test_report_each_target_uses_its_own_run(tmp_path, monkeypatch):
    from src.models import RunState
    urls = tmp_path / "targets.txt"
    urls.write_text("https://example.invalid/a\nhttps://example.invalid/b\n")
    ids = iter([40, 17])

    def batch(*args, on_round, **kwargs):
        state = RunState(run_id=next(ids))
        on_round(cli.RoundOutcome(index=1, outcome="success", state=state))
        return 1, 0

    report = MagicMock()
    monkeypatch.setattr(cli, "run_batch", batch)
    monkeypatch.setattr(cli, "_report_reliability", report)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--url-file", str(urls), "-H", str(tmp_path / "history.db"), "--report-alpha"])
    assert exc.value.code == 0
    assert [call.args[2] for call in report.call_args_list] == [40, 17]


def test_filtered_history_api_agrees_with_download(tmp_path, monkeypatch):
    api = console(tmp_path)
    with SubmissionHistory(str(tmp_path / "export.db")) as db:
        monkeypatch.setattr(api.service, "get_db", lambda: db)
        for _ in range(2):
            rid = db.start_run("local", 4, "edge", False)
            for i, status in enumerate(["success", "unknown", "success", "failed"], 1):
                db.record_submission_result(rid, i, status)
                if i < 4:
                    db.record_answer(rid, i, 1, "single", [1])
        filters = {"kind": "answers", "run_id": str(rid), "success_only": "1"}
        detail = json.loads(api.get_history_answers(b"", filters).body)
        exported = api.get_history_export(b"", filters).body.decode("utf-8-sig")
        rows = list(csv.DictReader(exported.splitlines()))
        assert len(rows) == len(detail["answers"]) == 2
        assert {row["final_status"] for row in rows} == {"success"}
        assert {row["run_id"] for row in rows} == {str(rid)}
        assert {int(row["submission_index"]) for row in rows} == {1, 3}


def test_cli_pending_first_row_cannot_become_fresh_run(tmp_path, isolate):
    path = str(tmp_path / "pending.db")
    url = "https://example.invalid/form"
    with SubmissionHistory(path) as db:
        rid = db.start_run(url, 2, "edge", False)
        db.start_replay(rid, "unconfirmed")
        db.reserve_row(rid, 1, 1)
    with pytest.raises(SystemExit) as exc:
        cli.main(["-u", url, "-H", path, "--resume"])
    assert exc.value.code == 2
    isolate.assert_not_called()


def test_advanced_preset_round_trip_and_invalid_import(tmp_path):
    cfg = {
        1: {"type": "single", "weights": [0.12345678, 0.87654322],
            "anchor": {"title": "态度", "signature": "single:2"},
            "dimension": "d", "reverse": True},
        2: {"type": "multi", "weights": [1, 2], "count_options": [1]},
        3: {"type": "matrix", "rows": [1, 2], "cols": [1, 2],
            "row_weights": {1: [1, 2], 2: [3, 4]}},
    }
    path = tmp_path / "advanced.json"
    config_io.save_weight_config(str(path), cfg)
    api = console(tmp_path)
    api.service.import_config(str(path))
    api.service.on_questions_detected([
        question(1, "态度"), dict(question(2, "多选"), type="multi"),
        dict(q=3, type="matrix", title="矩阵", rows=[1, 2], cols=[1, 2])])
    body = api.post_config_export(b"{}", {}).body
    path.write_bytes(body)
    assert config_io.load_weight_config(str(path))[0] == cfg
    copy = console(tmp_path)
    copy.post_config_import(json.dumps({"content": body.decode()}).encode(), {})
    for doc in [{"config": {}}, {"config": {"1": cfg[1], "01": cfg[1]}},
                {"config": cfg, "questions": {}}, {"config": cfg, "meta": []}]:
        with pytest.raises(ValidationError):
            copy.post_config_import(json.dumps({"content": json.dumps(doc)}).encode(), {})
        assert copy.service.current_config_for_export() == cfg


def test_replay_commit_error_preserves_pending_row(tmp_path, monkeypatch):
    reverse_fill.begin_replay(str(create_table(tmp_path, ".csv")))
    run = MagicMock(return_value="success")
    monkeypatch.setattr("src.pipeline.run_one_submission", run)
    notify = MagicMock()
    with SubmissionHistory(str(tmp_path / "rollback.db")) as db:
        db._conn.execute("""CREATE TRIGGER simulate_failure BEFORE INSERT ON submissions
                            BEGIN SELECT RAISE(ABORT, 'test rollback'); END""")
        with pytest.raises(reverse_fill.ReplayBlocked, match="保存失败"):
            cli.run_batch("local", 2, history_db=db, on_round=notify)
        rid = db.query_runs()[0]["id"]
        assert db.replay_progress(rid)["pending"] == 1
        assert db.replay_progress(rid)["consumed"] == 0
        assert db.resume_progress(rid) == (0, 0)
        assert reverse_fill.source_row() == 1
        assert run.call_count == 1
        notify.assert_not_called()


@pytest.mark.parametrize("cap, expected", [(3, 2), (6, 3)])
def test_target_budget_recorded_at_both_entry_points(tmp_path, monkeypatch, cap, expected):
    for web in (True, False):
        run = MagicMock(side_effect=["failed", "success", "success", "success"])
        monkeypatch.setattr("src.pipeline.run_one_submission", run)
        with SubmissionHistory(str(tmp_path / f"{web}.db")) as db:
            if web:
                api = console(tmp_path)
                monkeypatch.setattr(api.service, "get_db", lambda: db)
                api.session.count = 3
                api.session.quota = True
                api.session.max_attempts = cap
                api.service.start_run()
                assert api.service.wait_for_run(3)
            else:
                cli.run_batch("local", 3, history_db=db, target_success=True, max_attempts=cap)
            rid = db.query_runs()[0]["id"]
            assert run.call_count == expected + 1
            assert db.resume_progress(rid) == (expected, 1)
            assert db.run_limits(rid)["reason"] == ("exhausted" if cap == 3 else "finished")


def test_resume_anchored_snapshot_must_match_before_start(tmp_path, monkeypatch):
    api = console(tmp_path)
    api.service._run_batch = MagicMock()
    monkeypatch.setattr(api.service, "_confirm", lambda *args: True)
    old = {1: dict(type="single", weights=[1, 0],
                   anchor={"title": "原题", "signature": "single:2"})}
    with SubmissionHistory(str(tmp_path / "anchored.db")) as db:
        monkeypatch.setattr(api.service, "get_db", lambda: db)
        rid = db.start_run(api.session.url, 3, "edge", False, weight_config=old)
        db.record_submission_result(rid, 1, "success")
        db.save_limits(rid, "attempts", 3, True)
        api.service.on_questions_detected([question(1, "新题")])
        api.service.start_run()
        api.service._run_batch.assert_not_called()
        api.service.on_questions_detected([question(1, "新题"), question(2, "原题")])
        api.service.start_run()
        assert api.service.wait_for_run(3)
        options = api.service._run_batch.call_args.kwargs
        assert options["weight_config"] == {2: old[1]}
        assert options["manual_submit"] is True


@pytest.mark.parametrize("prior", ["unknown", "unrecorded"])
@pytest.mark.parametrize("decision", ["success", "failed"])
def test_pending_review_is_atomic_audited_and_not_a_submission(
        tmp_path, monkeypatch, isolate, prior, decision):
    api = console(tmp_path)
    with SubmissionHistory(str(tmp_path / "audit.db")) as db:
        monkeypatch.setattr(api.service, "get_db", lambda: db)
        rid = db.start_run("local", 4, "edge", False)
        db.start_replay(rid, "digest")
        db.reserve_row(rid, 1, 1)
        db.finish_replay(rid, 1, "success", "{}")
        db.reserve_row(rid, 2, 2)
        db.record_answer(rid, 2, 1, "single", [2])
        if prior == "unknown":
            db.finish_replay(rid, 2, prior, "{}")
        payload = dict(run_id=rid, attempt=2, source_row=2, decision=decision, confirmed=True)

        def post(**changes):
            return api.handle("POST", "/api/history/review",
                              body=json.dumps({**payload, **changes}).encode())

        assert post().status == 400
        db.finish_run(rid, 1, int(prior == "unknown"), 1.0, "interrupted")
        for invalid in [dict(run_id=rid+1), dict(confirmed=False), dict(attempt=1),
                        dict(source_row=1), dict(decision="unknown"), dict(run_id=True)]:
            assert post(**invalid).status == 400
        assert db.attempt_summary(rid)["pending"]["attempt"] == 2
        assert post().status == 200
        assert post().status == 400
        summary = db.attempt_summary(rid)
        assert summary["pending"] is None
        review, = summary["reviews"]
        assert (review["previous_status"], review["decision"]) == (prior, decision)
        done = 1 + int(decision == "success")
        assert db.replay_progress(rid)["consumed"] == done
        assert db.resume_progress(rid) == (done, 2 - done)
        assert db.stats_summary()["total_success"] == done
        assert db.export_answers()[0]["final_status"] == decision
        assert db.query_runs()[0]["status"] == "interrupted"
        isolate.assert_not_called()


def test_v6_review_migration_and_transaction_rollback(tmp_path):
    import sqlite3
    path = str(tmp_path / "v6.db")
    with SubmissionHistory(path) as db:
        rid = db.start_run("local", 2, "edge", False)
        db.start_replay(rid, "digest")
        db.reserve_row(rid, 1, 1)
        db.finish_run(rid, 0, 0, 1, "interrupted")
        db._conn.executescript("DROP TABLE replay_reviews; DROP TABLE manual_answers;"
                               "PRAGMA user_version=6;")
    with SubmissionHistory(path) as db:
        assert db._conn.execute("PRAGMA user_version").fetchone()[0] == 7
        db._conn.execute("""CREATE TRIGGER simulate_failure BEFORE UPDATE ON runs
                            BEGIN SELECT RAISE(ABORT, 'rollback'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            db.review_replay(rid, 1, 1, "success")
        assert not db.submission_statuses(rid)
        assert not db.attempt_summary(rid)["reviews"]
        assert db.replay_progress(rid)["pending"] == 1
        db._conn.execute("DROP TRIGGER simulate_failure")
        db.review_replay(rid, 1, 1, "failed")
        db._conn.execute("DELETE FROM runs WHERE id=?", (rid,))
        assert not db.attempt_summary(rid)["reviews"]
        assert not db._conn.execute("PRAGMA foreign_key_check").fetchall()


def test_manual_answer_readback_does_not_expose_disabled_text_or_stale_values(tmp_path):
    with SubmissionHistory(str(tmp_path / "privacy.db")) as db:
        rid = db.start_run("local", 1, "edge", False)
        db.save_limits(rid, "attempts", 1, True)
        db.record_answer(rid, 1, 1, "single", [1])
        db.record_answer(rid, 1, 2, "text", None)
        db.record_answer(rid, 1, 3, "sort", [3, 1, 2])
        assert db.manual_fields(rid, 1, True) == {"1": "single"}
        db.save_manual_answers(rid, 1, {"1": [2], "2": "private", "3": [1], "4": "extra"}, True)
        rows = db.export_answers()
        assert rows[0]["options_selected"] == "[2]"
        assert rows[1]["text_answer"] is None
        assert rows[2]["answer_source"] == "manual_unverified"
        assert db._conn.execute("SELECT count(*) FROM manual_answers").fetchone()[0] == 1
        db.record_answer(rid, 1, 1, "single", [3])
        assert not db._conn.execute("SELECT * FROM manual_answers").fetchall()


def test_structure_audit_rejects_changes_after_plan(monkeypatch):
    from src import detection, plan
    original = [question(i, str(i)) for i in (1, 2, 3)]
    probe = MagicMock(side_effect=[original, original[:2], original])
    monkeypatch.setattr(detection, "inspect_static_questions", probe)
    result = detection.inspect_loaded_questions(None, samples=3, interval=0)
    assert result[-1]["branch_pending"]
    monkeypatch.setattr(config, "WEIGHT_CONFIG", {
        i: dict(dimension="d", type="single") for i in (1, 2, 3)})
    plan.configure(0.8, 50)
    try:
        assert "条件分支" in plan.ensure_plan(result)[0]
        plan.ensure_plan(original)
        assert plan.ready() and not plan.check_loaded_structure(original)
        assert "3" in plan.check_loaded_structure(original[:2])
        assert not plan.ready()
    finally:
        plan.end_session()
