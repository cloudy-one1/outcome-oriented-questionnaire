"""``webui/session.py`` 与 ``webui/service.py`` 的离线契约（设计稿 §10 步骤 1）。

这一层是 webui"可测的那一半"：不 import tkinter、不起 HTTP、不碰真浏览器 ——
探测与扫码全部对着假 driver / 假解码器跑，``spawn`` 注入成同步执行，
所以线程里的分支也能一行行走到（Tk 那份 controller 的 worker 长期只有 37% 覆盖，
就是因为闭包里的分支没法不起浏览器就测）。

钉住的东西分三类：

    1. **校验真的在服务端**（§5 修第 1、2 条）：手输非数字、0、10000、无 scheme 的 URL
       都要被拒并给出人话；Tk 那边是"点了没反应"。
    2. **刻意原样保留的行为**（§5「不碰」）：UC 在切到 Edge 后不清零、URL 静默截断 500、
       GUI 侧隐私默认 True。这些不是漏改，是决定不改 —— 所以要有测试钉住，
       免得下一个人当 bug 顺手"修好"。
    3. **降级路径的文案**：可选依赖缺失时用户看到什么，与 Tk 宿主逐字对齐。
"""

from __future__ import annotations

import json
import os
import threading

import pytest

from src import config as cfg_module
from webui.session import (
    Availability,
    RunSession,
    SessionPaths,
    ValidationError,
)
from webui.service import WebService, format_weights_for_entry


# ------------------------------------------------------------------ 假件


class FakeSwitchTo:
    def __init__(self, driver):
        self.driver = driver

    def frame(self, index):
        self.driver.frame = index

    def default_content(self):
        self.driver.frame = None


class FakeDriver:
    """够用的 Selenium 替身：只实现探测路径真调的那几个方法。"""

    def __init__(self, *, counts=(3,), ready="complete", get_error=None):
        self.counts = list(counts)          # [主文档, frame0, frame1, ...]
        self.ready = ready
        self.get_error = get_error
        self.frame = None
        self.switch_to = FakeSwitchTo(self)
        self.visited: list[str] = []
        self.quit_called = False

    def get(self, url):
        self.visited.append(url)
        if self.get_error:
            raise self.get_error

    def execute_script(self, js):
        if "readyState" in js:
            return self.ready
        if "iframe" in js:
            return max(0, len(self.counts) - 1)
        idx = 0 if self.frame is None else self.frame + 1
        return self.counts[idx] if idx < len(self.counts) else 0

    def quit(self):
        self.quit_called = True


class Recorder:
    def __init__(self):
        self.events: list[tuple[str, object]] = []

    def __call__(self, kind, payload):
        self.events.append((kind, payload))

    def kinds(self):
        return [k for k, _ in self.events]

    def last(self, kind):
        for k, payload in reversed(self.events):
            if k == kind:
                return payload
        raise AssertionError(f"没有 {kind} 事件")


def make_session(root, **flags):
    paths = SessionPaths(str(root))
    avail = Availability(**{"config_io": True, "history": True, "qr": True,
                            "selenium": True, **flags})
    rec = Recorder()
    return RunSession(paths=paths, availability=avail, emit=rec), rec


@pytest.fixture(autouse=True)
def _clean_weight_config():
    cfg_module.WEIGHT_CONFIG.clear()
    yield
    cfg_module.WEIGHT_CONFIG.clear()


@pytest.fixture()
def session(tmp_path):
    """每个用例一棵独立的数据树 —— 否则「有没有默认配置文件」会跨用例串味。"""
    return make_session(tmp_path / "data")


#: 测试里习惯用的短名 → WebService 的形参名
_RENAMES = {
    "save": "save_weight_config",
    "load": "load_weight_config",
    "validate": "validate_weight_config",
    "build": "build_config",
    "detect": "detect_questions",
    "verification_showing": "is_smart_verification_showing",
    "wait_verification": "wait_for_manual_verification",
}
#: 与形参同名的依赖，给了就透传、没给就用 WebService 自己的默认值
_PASSTHROUGH = ("create_driver", "decode_qr", "spawn", "sleeper",
                "history_db_cls", "confirm", "run_batch_fn", "join_timeout")


def make_service(sess, **kw):
    """装配一个 WebService，外部依赖全部换成替身。

    **未知关键字直接报错**：这里原来是 `params = dict(decode_qr=kw.get("decode_qr"), ...)`
    那种白名单读法，传一个不在名单里的键（比如 `history_db_cls`）会被**静默丢弃**，
    于是测试以为注入了真库、实际拿到的是刚建好的空库 —— 断言全绿而什么都没测。
    本轮写历史用例时就踩了这个坑，所以改成"透传 + 拒绝未知"。
    """
    params = {new: kw.pop(old, None) for old, new in _RENAMES.items()}
    for name in _PASSTHROUGH:
        if name in kw:
            params[name] = kw.pop(name)
    params["spawn"] = params.get("spawn") or (lambda fn: fn())
    params["sleeper"] = params.get("sleeper") or (lambda _s: None)
    if kw:
        raise TypeError(f"make_service 不认这些参数（会被静默丢弃）：{sorted(kw)}")
    return WebService(sess, **params)


def logs_of(sess):
    return [(row["tag"], row["text"]) for row in sess.log_lines]


# ================================================================== session


def test_url_is_stripped_but_not_otherwise_restricted(session):
    """只校验 scheme 与非空 —— 不加新限制（设计稿 §5 修第 2 条）。"""
    sess, _ = session
    sess.set_field("url", "  https://ww.wjx.top/vm/abc.aspx  ")
    assert sess.url == "https://ww.wjx.top/vm/abc.aspx"
    sess.set_field("url", "http://insecure.example/x")   # http 照样放行
    assert sess.url.startswith("http://")


def test_empty_url_is_rejected_with_a_readable_message(session):
    sess, _ = session
    with pytest.raises(ValidationError, match="不能为空"):
        sess.set_field("url", "   ")


def test_url_without_scheme_is_rejected(session):
    sess, _ = session
    with pytest.raises(ValidationError, match="http"):
        sess.set_field("url", "ww.wjx.top/vm/abc")


def test_long_url_is_still_truncated_to_500_like_tk_does(session):
    """Tk 会把 URL 截到 500 后真的拿去导航 —— 刻意原样保留，所以钉住而不是修好。"""
    sess, _ = session
    sess.set_field("url", "https://x.test/" + "a" * 600)
    assert len(sess.url) == 500


def test_count_accepts_string_input_and_rejects_junk(session):
    sess, _ = session
    sess.set_field("count", "12")
    assert sess.count == 12
    # Tk 在这里抛未捕获 TclError，表现为"点了没反应"
    with pytest.raises(ValidationError, match="整数"):
        sess.set_field("count", "abc")


@pytest.mark.parametrize("bad", [0, -1, 10000, 99999])
def test_count_range_is_enforced_on_typed_input(session, bad):
    """Tk 只在 +/− 按钮上夹范围，手输不受约束。"""
    sess, _ = session
    with pytest.raises(ValidationError, match="1 ~ 9999"):
        sess.set_field("count", bad)


@pytest.mark.parametrize("ok", [1, 9999, "5"])
def test_count_accepts_the_ends_of_the_range(session, ok):
    sess, _ = session
    sess.set_field("count", ok)
    assert sess.count == int(ok)


def test_browser_is_normalized_and_unknown_is_rejected(session):
    sess, _ = session
    sess.set_field("browser", "Edge")
    assert sess.browser == "edge"
    with pytest.raises(ValidationError, match="firefox"):
        sess.set_field("browser", "firefox")


def test_uc_stays_set_when_browser_moves_to_edge(session):
    """刻意不清零 —— 与 Tk 宿主一致（§5「不碰」第一条）。"""
    sess, _ = session
    sess.set_field("browser", "chrome")
    sess.set_field("use_uc", True)
    sess.set_field("browser", "edge")
    assert sess.use_uc is True


def test_privacy_default_matches_the_tk_host_not_the_cli(session):
    sess, _ = session
    assert sess.no_record_text is True


def test_unknown_field_is_rejected(session):
    sess, _ = session
    with pytest.raises(ValidationError, match="未知字段"):
        sess.set_field("total_rounds", 5)


def test_log_rows_get_increasing_line_numbers_and_tags(session):
    sess, rec = session
    first = sess.log("第一行", "OK")
    second = sess.log("第二行")
    assert (first["n"], second["n"]) == (1, 2)
    assert first["tag"] == "OK" and second["tag"] == "INFO"
    assert len(first["ts"]) == 8           # HH:MM:SS
    assert rec.last("log") is second       # 每条都推给出口


def test_log_ring_buffer_drops_oldest_not_newest(tmp_path):
    sess = RunSession(paths=SessionPaths(str(tmp_path)), log_capacity=3)
    for i in range(5):
        sess.log(f"行 {i}")
    assert [r["text"] for r in sess.log_lines] == ["行 2", "行 3", "行 4"]
    assert sess._log_seq == 5              # 行号继续往前走，不回卷


def test_broken_emit_sink_cannot_break_the_caller(tmp_path):
    def boom(_kind, _payload):
        raise RuntimeError("sink is gone")

    sess = RunSession(paths=SessionPaths(str(tmp_path)), emit=boom)
    sess.log("照常")
    sess.set_status("运行中...")
    sess.update_progress(success=1, fail=0, current_round=1, total_rounds=2)
    assert sess.status == "运行中..."


def test_a_state_event_and_an_older_response_never_share_a_number(session):
    """SSE 载荷的号必须和内容在同一次加锁里定下来。

    ``emit("state", snapshot())`` 先求实参再取号，广播出去的载荷因此带着**变更前**
    的号；一份在处理线程里早读好、晚一步才送到浏览器的 HTTP 响应和它同号，而前端
    只认号更大的 —— 新事件被旧响应挤掉。实测症状：探测完成后权重表整块不出现，
    日志却写着探测成功（``test_webui_e2e`` 里等 13 行那条超时）。
    """
    sess, rec = session
    in_flight = sess.snapshot()             # 处理线程读好了，还没回给浏览器
    sess.set_field("count", 7)              # worker 在这期间改了状态并广播
    fresh = rec.last("state")
    assert fresh["form"]["count"] == 7
    assert fresh["rev"] > in_flight["rev"]  # 同号 = 这次广播在前端被丢掉


def test_writing_weight_texts_broadcasts_the_new_table(session):
    """权重表是快照的一部分：静默写会让前端按号丢掉自己刚敲进去的那一格。"""
    sess, rec = session
    sess.set_questions([{"q": 1, "type": "single", "title": "t",
                         "choices": ["a", "b"]}])
    sess.set_weight_texts({1: "0.7,0.3"})
    sent = rec.last("state")
    assert sent["table"][0]["text"] == "0.7,0.3"
    assert sent["rev"] == sess.snapshot()["rev"]


def test_status_event_carries_a_tone_name_not_a_hex_color(session):
    sess, rec = session
    sess.set_status("运行中...")
    assert rec.last("status") == {"text": "运行中...", "tone": "running"}
    sess.set_status("随便什么")
    assert rec.last("status")["tone"] == "neutral"


def test_busy_set_replaces_tk_button_disabling(session):
    sess, rec = session
    sess.begin_command("detect")
    assert sess.is_busy("detect")
    assert "detect" in rec.last("state")["busy"]
    sess.end_command("detect")
    assert not sess.is_busy("detect")


def test_progress_percent_is_zero_when_nothing_is_planned(session):
    sess, rec = session
    sess.update_progress(success=0, fail=0, current_round=0, total_rounds=0)
    assert rec.last("progress")["percent"] == 0.0
    sess.update_progress(success=3, fail=1, current_round=4, total_rounds=8)
    assert rec.last("progress")["percent"] == pytest.approx(50.0)


def test_the_run_lifecycle_broadcasts_running_as_state(session):
    """按钮禁用态读的是 ``running``，而 ``set_status`` 只发 ``status`` 事件。

    少了这三处广播，"跑完了"就**没有推送通道**：界面只能等下一次 HTTP 往返、
    SSE 重连或队列溢出的 ``gap`` 才把「开始运行」重新点亮。CI 上就是这么红的 ——
    批次收尾时在途的 ``POST /api/stop`` 响应还带着 ``running=true``，比本机慢一点
    就正好盖在收尾之后（``test_pressing_stop_brakes_the_batch_at_a_round_boundary``）。
    """
    sess, rec = session
    sess.start_run(3)
    assert rec.last("state")["running"] is True
    sess.request_stop()
    assert rec.last("state")["status"] == "正在停止..."
    sess.finish_run()
    done = rec.last("state")
    assert (done["running"], done["status"]) == (False, "就绪")
    assert done["rev"] == sess.snapshot()["rev"]     # 播出去的就是现在这份


def test_request_stop_while_idle_broadcasts_nothing(session):
    """没在跑的时候按停止不该把整份快照推一遍（前端会白刷一次按钮禁用态）。"""
    sess, rec = session
    before = len([k for k, _ in rec.events if k == "state"])
    sess.request_stop()
    assert len([k for k, _ in rec.events if k == "state"]) == before


def test_request_stop_only_while_running(session):
    sess, _ = session
    sess.request_stop()
    assert sess.status == "就绪"
    sess.start_run(3)
    sess.request_stop()
    assert sess.status == "正在停止..."
    sess.finish_run()
    assert (sess.running, sess.status) == (False, "就绪")


def test_idle_status_restore_is_a_no_op_during_a_run(session):
    """后台命令收尾那句「就绪」不能盖掉长跑状态。

    按钮禁用态由 ``running`` 单独驱动，所以真出问题时只有状态条这一行文字在说谎 ——
    见 ``test_a_detect_that_lands_after_the_run_started``。
    """
    sess, rec = session
    sess.start_run(3)
    sess.restore_idle_status("就绪")
    assert (sess.running, sess.status) == (True, "运行中...")
    assert rec.last("status")["text"] == "运行中..."

    sess.finish_run()
    sess.restore_idle_status("就绪")
    assert sess.status == "就绪"


def test_detecting_questions_seeds_weight_texts_and_keeps_edited_ones(session):
    """探测完每行要有预填（等权重串），已经改过的不能被覆盖。"""
    sess, _ = session
    sess.set_weight_texts({1: "0.5,0.5"})
    sess.set_questions([{"q": 1, "type": "single", "choices": ["a", "b"]},
                        {"q": 2, "type": "scale", "scale": 5}])
    assert sess.weight_texts == {1: "0.5,0.5", 2: "1,1,1,1,1"}
    rows = sess.table_rows()
    assert [(r["q"], r["label"], r["n"]) for r in rows] == [
        (1, "单选", "2"), (2, "量表", "1~5")]


def test_the_web_table_describes_a_row_the_way_the_desktop_does(session):
    """同一题在两个界面要读出一样的话。

    胶囊文案与"选项/空数"那一列各有两份实现（配色不同、布局不同），所以
    ``matrix_scale`` 漏登记时桌面版退化成了 "MATR / 0"、webui 会退化成 "其它 / 0" ——
    这种小表分头演化是最容易出的偏差，而它只让人看不懂这一行，不会报错。
    """
    sess, _ = session
    sess.set_questions([
        {"q": 1, "type": "matrix_scale", "title": "按行打分",
         "rows": ["q7_0", "q7_1"], "cols": ["1", "2", "3", "4", "5"]},
        {"q": 2, "type": "scale", "title": "NPS", "scale": 10, "scale_min": 0},
    ])
    assert [(r["label"], r["n"]) for r in sess.table_rows()] == [
        ("矩量", "2行 × 5列"), ("量表", "0~10")]
    assert sess.weight_texts[2] == ",".join(["1"] * 11), "0~10 是 11 格，不是 10 格"


def test_snapshot_reports_availability_and_limits(session):
    sess, _ = session
    snap = sess.snapshot()
    assert snap["availability"]["config_io"] is True
    assert snap["limits"] == {"count_min": 1, "count_max": 9999}
    assert snap["form"]["count"] == 1
    assert snap["questions"] == 0


def test_paths_are_snapshotted_once(tmp_path):
    paths = SessionPaths(str(tmp_path))
    assert paths.config_dir == os.path.join(str(tmp_path), "configs")
    assert paths.default_config_path.endswith(
        os.path.join("configs", "default_weight_config.json"))
    assert paths.history_db_path.endswith(os.path.join("data", "history.db"))


def test_availability_probe_returns_a_usable_snapshot():
    avail = Availability.probe()
    assert isinstance(avail, Availability)
    assert set(avail.as_dict()) == {"config_io", "history", "qr", "selenium"}
    # 这个仓库的测试环境里 config_io 与 history 一定在，探测说假话要能被发现
    assert avail.config_io is True
    assert avail.history is True


# ================================================================== service


def test_detect_without_selenium_says_so_and_starts_no_thread(session):
    sess, _ = session
    sess.set_field("url", "https://x.test/s")
    spawned: list = []
    svc = make_service(sess, create_driver=None, spawn=spawned.append)
    svc.detect_questions()
    assert spawned == []
    assert ("FAIL", "探测模块未加载，请检查 src 导入") in logs_of(sess)


def test_detect_with_empty_url_raises_instead_of_popping_a_dialog(session):
    sess, _ = session
    svc = make_service(sess, create_driver=lambda *a, **k: FakeDriver(),
                       detect=lambda d: [])
    with pytest.raises(ValidationError, match="URL"):
        svc.detect_questions()


def test_detect_happy_path_lands_questions_and_cleans_up(session):
    sess, _ = session
    driver = FakeDriver(counts=(7,))
    seen: dict = {}

    def create(browser, use_uc=False, **kw):
        seen["browser"], seen["use_uc"] = browser, use_uc
        return driver

    def detect(d):
        return [{"q": 1, "type": "single", "choices": ["a", "b"]},
                {"q": 2, "type": "scale"}]

    sess.set_field("url", "https://x.test/s")
    sess.set_field("browser", "chrome")
    sess.set_field("use_uc", True)
    svc = make_service(sess, create_driver=create, detect=detect)
    svc.detect_questions()

    assert seen == {"browser": "chrome", "use_uc": True}
    assert driver.visited == ["https://x.test/s"]
    assert driver.quit_called is True
    assert len(sess.questions) == 2
    assert ("OK", "探测完成，共 2 题（1 单选、1 量表）") in logs_of(sess)
    assert sess.status == "就绪"
    assert not sess.is_busy("detect")


def test_detect_passes_edge_and_uc_false_to_the_factory(session):
    """UC 在 Edge 下仍原样传下去 —— 引擎侧自己忽略，宿主不擅自改值。"""
    sess, _ = session
    calls: dict = {}

    def create(browser, use_uc=False, **kw):
        calls.update(browser=browser, use_uc=use_uc)
        return FakeDriver()

    sess.set_field("url", "https://x.test/s")
    sess.set_field("browser", "edge")
    sess.set_field("use_uc", True)
    make_service(sess, create_driver=create,
                 detect=lambda d: [{"q": 1, "type": "single"}]).detect_questions()
    assert calls == {"browser": "edge", "use_uc": True}


def test_detect_falls_back_to_iframes_and_stays_in_the_found_frame(session):
    sess, _ = session
    driver = FakeDriver(counts=(0, 0, 5))

    def detect(d):
        # 找到题目的那一刻应当停在 frame 2 上
        assert d.frame == 1
        return [{"q": 1, "type": "single"}]

    sess.set_field("url", "https://x.test/s")
    make_service(sess, create_driver=lambda *a, **k: driver,
                 detect=detect).detect_questions()
    assert ("OK", "探测完成，共 1 题（1 单选）") in logs_of(sess)
    assert driver.quit_called is True


def test_detect_without_any_question_element_fails_before_calling_detect(session):
    sess, _ = session
    called: list = []
    driver = FakeDriver(counts=(0,))
    sess.set_field("url", "https://x.test/s")
    make_service(sess, create_driver=lambda *a, **k: driver,
                 detect=lambda d: called.append(1) or []).detect_questions()
    assert called == []
    assert ("FAIL", "未能在页面中找到题目元素") in logs_of(sess)
    assert driver.quit_called is True


def test_a_detect_that_lands_after_the_run_started_keeps_the_running_status(session):
    """探测线程的 ``driver.quit()`` 要一到两秒，收尾很容易落在「开始运行」之后。

    这一条钉的是 2026-09-25 浏览器 E2E 里抓到的画面：批次正在跑第 2/3 份，
    状态条却写着「就绪」。按钮是对的（禁用态看 ``running``），只有文字在骗人。
    """
    sess, _ = session
    driver = FakeDriver()
    sess.set_field("url", "https://x.test/s")
    svc = make_service(sess, create_driver=lambda *a, **k: driver,
                       detect=lambda d: [{"q": 1, "type": "single"}])
    sess.start_run(5)                       # 用户点了「开始运行」
    svc._detect_worker("https://x.test/s")  # 探测线程此刻才走到 finally
    assert sess.status == "运行中..."

    sess.finish_run()
    assert sess.status == "就绪"


def test_detect_verification_timeout_stops_and_reports(session):
    sess, _ = session
    driver = FakeDriver()
    sess.set_field("url", "https://x.test/s")
    make_service(
        sess,
        create_driver=lambda *a, **k: driver,
        detect=lambda d: [{"q": 1, "type": "single"}],
        verification_showing=lambda d: True,
        wait_verification=lambda d: False,
    ).detect_questions()
    tag_text = logs_of(sess)
    assert ("WARN", "检测到验证码，请在浏览器中手动完成...") in tag_text
    assert ("FAIL", "验证超时，探测失败") in tag_text
    assert sess.status == "就绪"


def test_detect_verification_cleared_continues(session):
    sess, _ = session
    sess.set_field("url", "https://x.test/s")
    make_service(
        sess,
        create_driver=lambda *a, **k: FakeDriver(),
        detect=lambda d: [{"q": 1, "type": "single"}],
        verification_showing=lambda d: True,
        wait_verification=lambda d: True,
    ).detect_questions()
    assert ("OK", "探测完成，共 1 题（1 单选）") in logs_of(sess)


def test_detect_reports_driver_errors_and_still_releases_busy(session):
    sess, _ = session
    driver = FakeDriver(get_error=RuntimeError("net down"))
    sess.set_field("url", "https://x.test/s")
    make_service(sess, create_driver=lambda *a, **k: driver,
                 detect=lambda d: []).detect_questions()
    assert ("FAIL", "探测失败: RuntimeError: net down") in logs_of(sess)
    assert not sess.is_busy("detect")
    assert sess.status == "就绪"


def test_detect_with_zero_questions_reports_it(session):
    sess, _ = session
    sess.set_field("url", "https://x.test/s")
    make_service(sess, create_driver=lambda *a, **k: FakeDriver(),
                 detect=lambda d: []).detect_questions()
    assert ("FAIL", "未探测到任何题目") in logs_of(sess)


def test_detect_is_not_started_twice_while_running(session):
    sess, _ = session
    sess.set_field("url", "https://x.test/s")
    spawned: list = []
    svc = make_service(sess, create_driver=lambda *a, **k: FakeDriver(),
                       detect=lambda d: [], spawn=spawned.append)
    svc.detect_questions()
    svc.detect_questions()
    assert len(spawned) == 1


def test_detect_summary_for_unrecognized_types(session):
    sess, _ = session
    make_service(sess).on_questions_detected([{"q": 1, "type": "weird"}])
    assert ("OK", "探测完成，共 1 题（未识别题型）") in logs_of(sess)


def test_qr_without_the_module_says_so(session):
    sess, _ = session
    make_service(sess, decode_qr=None).import_qr("whatever.png")
    assert ("FAIL", "二维码模块未加载，无法导入") in logs_of(sess)


def test_qr_success_fills_the_url_field(session):
    sess, _ = session
    svc = make_service(sess, decode_qr=lambda p: "https://x.test/ok")
    svc.import_qr(os.path.join("tmp", "码.png"))
    assert sess.url == "https://x.test/ok"
    assert ("OK", "二维码解析成功 ✓: https://x.test/ok") in logs_of(sess)
    assert sess.status == "就绪"
    assert not sess.is_busy("qr")


def test_qr_that_decodes_to_junk_is_not_written_into_the_field(session):
    sess, _ = session
    sess.set_field("url", "https://keep.me/x")
    make_service(sess, decode_qr=lambda p: "not a url").import_qr("c.png")
    assert sess.url == "https://keep.me/x"
    assert any(t == "FAIL" and "不是合法 URL" in x for t, x in logs_of(sess))


def test_qr_that_finds_nothing_reports_it(session):
    sess, _ = session
    make_service(sess, decode_qr=lambda p: None).import_qr("c.png")
    assert ("FAIL", "未识别到二维码内容 ✗") in logs_of(sess)


def test_qr_decoder_exception_is_reported_not_raised(session):
    sess, _ = session

    def boom(_p):
        raise ValueError("bad image")

    make_service(sess, decode_qr=boom).import_qr("c.png")
    assert any(t == "FAIL" and "bad image" in x for t, x in logs_of(sess))
    assert sess.status == "就绪"


def test_qr_import_while_busy_is_ignored(session):
    """连点两次 = 两次并发解码、并发 set_field("url")，谁后到谁说了算 —— 拦一下。

    begin_command 只做标记不拦人；守卫必须在它之前（与 detect_questions 的
    is_busy("detect") 早退同一条形状）。
    """
    sess, _ = session
    sess.begin_command("qr")
    calls: list = []
    make_service(sess, decode_qr=lambda p: calls.append(p) or None).import_qr("c.png")
    assert calls == [], "上一张还在解析时不该再解码"
    assert sess.is_busy("qr"), "在途的那一次照常占着 busy"


def test_export_without_config_io_says_so(session):
    sess, _ = session
    sess.availability.config_io = False
    make_service(sess, save=lambda *a, **k: None,
                 build=lambda: {1: {"type": "single"}}).export_config("out.json")
    assert ("FAIL", "未加载 src/config_io，无法导出配置") in logs_of(sess)


def test_export_with_nothing_parsed_warns_without_popping(session):
    sess, _ = session
    make_service(sess, save=lambda *a, **k: None, build=lambda: {}).export_config("o.json")
    assert ("WARN", "当前没有可导出的权重配置（请先探测题目）") in logs_of(sess)


def test_current_config_for_export_is_the_public_seam_for_the_api(session):
    """api 层只认这个方法；它没测到就等于导出接口的入口没人看过。"""
    sess, _ = session
    svc = make_service(sess, build=lambda: {1: {"type": "single"}})
    assert svc.current_config_for_export() == {1: {"type": "single"}}
    empty = make_service(sess, build=lambda: {})
    assert empty.current_config_for_export() is None


def test_export_without_any_probe_result_warns(session):
    """解析已接线：没探测过就是空 cfg，走 WARN 而不是报错。"""
    sess, _ = session
    make_service(sess, save=lambda *a, **k: None).export_config("o.json")
    assert ("WARN", "当前没有可导出的权重配置（请先探测题目）") in logs_of(sess)


def test_export_writes_meta_and_reports_relative_path(tmp_path, session):
    sess, _ = session
    sess.set_field("url", "https://x.test/s" + "y" * 300)
    saved: dict = {}

    def save(path, cfg, meta=None):
        saved["path"], saved["cfg"], saved["meta"] = path, cfg, meta

    target = os.path.join(sess.paths.user_data_root, "configs", "w.json")
    make_service(sess, save=save,
                 build=lambda: {1: {"type": "single", "weights": [1, 1]}}
                 ).export_config(target)
    assert saved["cfg"] == {1: {"type": "single", "weights": [1, 1]}}
    assert saved["meta"]["name"] == "w"
    assert saved["meta"]["survey_url"] == sess.url[:200]
    assert "共 1 道题" in saved["meta"]["description"]
    assert ("OK", f"✓ 已导出配置 → {os.path.join('configs', 'w.json')}") in logs_of(sess)


def test_export_survives_a_path_on_another_drive(tmp_path, session):
    """Tk 在 relpath 跨盘时抛 ValueError，导出明明成功了却报 FAIL。"""
    sess, _ = session
    done: list = []
    make_service(sess, save=lambda *a, **k: done.append(a[0]),
                 build=lambda: {1: {"type": "single"}}
                 ).export_config("Z:\\elsewhere\\w.json")
    assert done == ["Z:\\elsewhere\\w.json"]
    assert any(t == "OK" and "Z:" in x for t, x in logs_of(sess))


def test_export_logs_the_first_validation_warning(session):
    sess, _ = session
    make_service(
        sess,
        save=lambda *a, **k: None,
        validate=lambda cfg: ["Q1 权重和为 0", "Q2 长度不符"],
        build=lambda: {1: {}},
    ).export_config("o.json")
    assert any(t == "WARN" and "2 条警告" in x and "Q1 权重和为 0" in x
               for t, x in logs_of(sess))


def test_export_failure_is_reported(session):
    sess, _ = session

    def save(*a, **k):
        raise OSError("disk full")

    make_service(sess, save=save, build=lambda: {1: {}}).export_config("o.json")
    assert any(t == "FAIL" and "disk full" in x for t, x in logs_of(sess))


def test_save_default_creates_the_directory_and_uses_the_fixed_path(tmp_path, session):
    sess, _ = session
    written: dict = {}

    def save(path, cfg, meta=None):
        written["path"] = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)

    make_service(sess, save=save, build=lambda: {1: {"type": "single"}}
                 ).save_default_config()
    assert written["path"] == sess.paths.default_config_path
    assert os.path.exists(written["path"])
    assert any(t == "OK" and "另存默认" in x for t, x in logs_of(sess))


def test_import_missing_file_reports_failure(session):
    sess, _ = session
    with pytest.raises(ValidationError, match="配置文件不存在"):
        make_service(sess, load=lambda p: (None, None)).import_config("nope.json")


def test_import_replaces_the_global_config_rather_than_merging(session, tmp_path):
    """合并会让上一份配置里本份没有的题号静默残留。"""
    sess, _ = session
    cfg_module.WEIGHT_CONFIG.update({9: {"type": "single", "weights": [1, 1]}})
    path = tmp_path / "w.json"
    path.write_text("{}", encoding="utf-8")
    make_service(
        sess,
        load=lambda p: ({1: {"type": "single", "weights": [0.5, 0.5]}},
                        {"name": "我的配置"}),
    ).import_config(str(path))
    assert set(cfg_module.WEIGHT_CONFIG) == {1}
    assert any(t == "OK" and "我的配置" in x for t, x in logs_of(sess))


def test_import_covers_existing_rows_and_remembers_the_rest(session, tmp_path):
    """导入配置：表上有的行按配置覆盖，**表上没有的题号也先记下**。

    只写已有行是 v3.4 对拍抓到的一条真缺陷：新会话里表是空的 → 等于什么都没写进去，
    紧接着「探测题目」按等权重预填，点开始时那份表又被重新解析写回全局 —— 刚导入的
    配置静默消失。桌面版不走这条路，它的预填直接读全局 ``WEIGHT_CONFIG``。
    那句"同步到表格 N 道"仍然只数表上有的行，与桌面版逐字同口径。
    """
    sess, _ = session
    cfg_file = tmp_path / "w.json"
    cfg_file.write_text("{}", encoding="utf-8")
    sess.set_questions([{"q": 1, "type": "single"}, {"q": 2, "type": "single"}])
    make_service(
        sess,
        load=lambda p: ({1: {"type": "single", "weights": [0.25, 0.75]},
                         7: {"type": "single", "weights": [1, 1]}}, {}),
    ).import_config(str(cfg_file))
    assert sess.weight_texts[1] == "0.2500,0.7500"
    assert sess.weight_texts[2] == "", "配置里没有第 2 题 → 表上那行不该被改成别的"
    assert sess.weight_texts[7] == "1.0000,1.0000", "没行的题号要留下，探测回流时要用"
    assert [r["q"] for r in sess.table_rows()] == [1, 2], "记下不等于凭空多出一行"
    assert any("同步到表格 1 道" in x for _, x in logs_of(sess))


def test_import_rejects_a_config_the_cli_would_reject(session, tmp_path):
    """与 CLI --config 同一结论：校验列表里全部是错误级条目，拒绝而不是警告后照常载入。

    此前同一份坏配置在 CLI 硬退 2、在 Web 控制台逐条 WARN 后照常 apply ——
    两个入口对同一份配置结论相反。拒绝时现有配置必须原样不动。
    """
    sess, _ = session
    cfg_file = tmp_path / "w.json"
    cfg_file.write_text("{}", encoding="utf-8")
    cfg_module.WEIGHT_CONFIG.update({9: {"type": "single", "weights": [1, 1]}})
    with pytest.raises(ValidationError) as rejected:
        make_service(
            sess,
            load=lambda p: ({1: {}}, {}),
            validate=lambda cfg: ["A 有问题", "B 有问题"],
        ).import_config(str(cfg_file))
    assert "已拒绝载入" in str(rejected.value)
    texts = [x for _, x in logs_of(sess)]
    assert "[校验拒绝] A 有问题" in texts
    assert "[校验拒绝] B 有问题" in texts
    assert set(cfg_module.WEIGHT_CONFIG) == {9}, "拒绝载入时现有配置不能被动"


def test_import_reports_a_structurally_broken_file(session, tmp_path):
    sess, _ = session
    cfg_file = tmp_path / "broken.json"
    cfg_file.write_text("[]", encoding="utf-8")

    def load(_p):
        raise ValueError("顶层不是 object")

    with pytest.raises(ValidationError, match="顶层不是 object"):
        make_service(sess, load=load).import_config(str(cfg_file))


def test_auto_load_is_a_noop_without_a_default_file(session):
    sess, rec = session
    make_service(sess, load=lambda p: ({}, {})).auto_load_default_config()
    assert rec.kinds() == []


def test_auto_load_of_a_broken_default_file_degrades_to_one_log_line(session):
    """启动期任何失败都只降级，不许把服务起不来。"""
    sess, _ = session
    os.makedirs(os.path.dirname(sess.paths.default_config_path), exist_ok=True)
    with open(sess.paths.default_config_path, "w", encoding="utf-8") as fh:
        fh.write("{}")

    def load(_p):
        raise RuntimeError("坏文件")

    make_service(sess, load=load).auto_load_default_config()
    assert any(t == "FAIL" and "坏文件" in x for t, x in logs_of(sess))


# ------------------------------------------------------- cfg → 表格字符串


def test_format_weights_prefers_weights():
    assert format_weights_for_entry({"weights": [0.5, 0.5]}) == "0.5000,0.5000"


def test_format_weights_falls_back_to_options():
    assert format_weights_for_entry({"options": ["张三", "李四"]}) == "张三,李四"


def test_format_weights_renders_matrix_rows_sorted_numerically():
    cfg = {"row_weights": {"10": [1, 0], "2": [0, 1], "1": [1, 1]}}
    assert format_weights_for_entry(cfg) == "1:1,1 | 2:0,1 | 10:1,0"


def test_format_weights_survives_mixed_numeric_and_slot_keys():
    """行号键与矩阵量表的提交槽名键混在一份配置里时不能炸。

    row_weights 的键域有两种：GUI/JSON 写的行号（"1"、2）与探测记下的槽名
    （"q3_0"）。此前 sorted() 直接对两种键互比 → TypeError，
    整张权重表的渲染（format_weights_for_entry 的调用方）死在这一格。
    """
    cfg = {"row_weights": {"q3_1": [0, 1], 2: [1, 0], "q3_0": [1, 1], "10": [0, 0]}}
    assert format_weights_for_entry(cfg) == "2:1,0 | 10:0,0 | q3_0:1,1 | q3_1:0,1"


def test_format_weights_of_an_empty_entry_is_blank():
    assert format_weights_for_entry({}) == ""
    assert format_weights_for_entry({"row_weights": {}}) == ""


# ================================================ 降级与收尾路径（补覆盖）


def test_save_default_without_config_io_says_so(session):
    sess, _ = session
    sess.availability.config_io = False
    make_service(sess, save=lambda *a, **k: None,
                 build=lambda: {1: {}}).save_default_config()
    assert ("FAIL", "未加载 src/config_io，无法另存默认配置") in logs_of(sess)


def test_save_default_with_nothing_parsed_warns(session):
    sess, _ = session
    make_service(sess, save=lambda *a, **k: None,
                 build=lambda: {}).save_default_config()
    assert ("WARN", "当前没有可导出的权重配置（请先探测题目）") in logs_of(sess)


def test_save_default_reports_a_write_failure(session):
    sess, _ = session

    def save(*a, **k):
        raise PermissionError("read only")

    make_service(sess, save=save, build=lambda: {1: {}}).save_default_config()
    assert any(t == "FAIL" and "read only" in x for t, x in logs_of(sess))


def test_import_without_config_io_says_so(session):
    sess, _ = session
    sess.availability.config_io = False
    with pytest.raises(ValidationError, match="未加载 src/config_io"):
        make_service(sess, load=lambda p: ({}, {})).import_config("w.json")


def test_auto_load_degrades_when_applying_the_config_blows_up(session, monkeypatch):
    """启动路径上任何异常都只留一句 WARN —— 一个坏默认文件不该拦停整个服务。

    要 patch 的是 ``webui.service`` 里那个已绑定的名字，不是 ``src.config_io`` 的模块属性：
    ``from x import y`` 在导入时就绑好了，改模块属性骗不过去。
    """
    import webui.service as svc_mod

    sess, _ = session
    os.makedirs(os.path.dirname(sess.paths.default_config_path), exist_ok=True)
    with open(sess.paths.default_config_path, "w", encoding="utf-8") as fh:
        fh.write("{}")

    def blow_up(*a, **k):
        raise TypeError("题号必须是整数")

    monkeypatch.setattr(svc_mod, "apply_weight_config", blow_up)
    make_service(
        sess, load=lambda p: ({"x": {"type": "nope"}}, {}),
    ).auto_load_default_config()
    assert any(t == "WARN" and "自动载入默认配置跳过" in x for t, x in logs_of(sess))


def test_a_driver_that_refuses_to_quit_still_finishes_cleanly(session):
    sess, _ = session

    class NastyDriver(FakeDriver):
        def quit(self):
            raise RuntimeError("browser already gone")

    sess.set_field("url", "https://x.test/s")
    make_service(sess, create_driver=lambda *a, **k: NastyDriver(),
                 detect=lambda d: [{"q": 1, "type": "single"}]).detect_questions()
    assert ("OK", "探测完成，共 1 题（1 单选）") in logs_of(sess)
    assert not sess.is_busy("detect")


def test_a_page_that_never_becomes_ready_still_gets_probed(session):
    """readyState 等不到只 debug —— 与 Tk 宿主一样继续往下探。"""
    sess, _ = session

    class StuckDriver(FakeDriver):
        def execute_script(self, js):
            if "readyState" in js:
                raise RuntimeError("wait timed out")
            return super().execute_script(js)

    driver = StuckDriver()
    sess.set_field("url", "https://x.test/s")
    make_service(sess, create_driver=lambda *a, **k: driver,
                 detect=lambda d: [{"q": 1, "type": "single"}]).detect_questions()
    assert ("OK", "探测完成，共 1 题（1 单选）") in logs_of(sess)


def test_the_default_spawn_really_starts_a_thread(session):
    """生产用的是默认 spawn；测试全注入同步执行会把它整条留成死代码。"""
    import threading

    sess, _ = session
    done = threading.Event()
    sess.set_field("url", "https://x.test/s")
    # 直接构造 WebService 时，验证那两个函数用的是**真实现** —— 它对假 driver
    # 回了句"有验证码"，于是真等 120s。这条测的是默认 spawn，不是默认依赖。
    svc = WebService(sess, create_driver=lambda *a, **k: FakeDriver(),
                     detect_questions=lambda d: done.set() or [],
                     is_smart_verification_showing=lambda d: False,
                     sleeper=lambda _s: None)
    svc.detect_questions()
    assert done.wait(5), "默认 spawn 没把 worker 跑起来"


@pytest.mark.parametrize("broken", [
    "src.config_io", "src.history", "src.qr_utils", "selenium",
])
def test_probe_reports_false_for_whichever_optional_import_breaks(monkeypatch, broken):
    real_import = __import__

    def fake_import(name, *a, **k):
        if name == broken:
            raise ImportError(f"{name} is gone")
        return real_import(name, *a, **k)

    monkeypatch.setitem(__import__("builtins").__dict__, "__import__", fake_import)
    avail = Availability.probe()
    key = {"src.config_io": "config_io", "src.history": "history",
           "src.qr_utils": "qr", "selenium": "selenium"}[broken]
    assert getattr(avail, key) is False


def test_probe_reports_true_for_everything_present_here():
    """这台机器上 config_io / history / selenium 一定在；探测说假话要当场被抓住。"""
    avail = Availability.probe()
    assert (avail.config_io, avail.history, avail.selenium) == (True, True, True)


def test_detect_without_selenium_skips_the_ready_wait(session, monkeypatch):
    """没装 selenium 时不该去等 readyState —— 直接照现在的 DOM 探。"""
    import webui.service as svc_mod

    sess, _ = session
    sess.set_field("url", "https://x.test/s")
    monkeypatch.setattr(svc_mod, "WebDriverWait", None)
    make_service(sess, create_driver=lambda *a, **k: FakeDriver(),
                 detect=lambda d: [{"q": 1, "type": "single"}]).detect_questions()
    assert ("OK", "探测完成，共 1 题（1 单选）") in logs_of(sess)


def test_verification_without_a_waiter_continues_the_probe(session):
    """说得出"有验证码"却没人等它过去 —— 与 Tk 宿主一样继续往下探，不卡住。"""
    sess, _ = session
    sess.set_field("url", "https://x.test/s")
    make_service(
        sess,
        create_driver=lambda *a, **k: FakeDriver(),
        detect=lambda d: [{"q": 1, "type": "single"}],
        verification_showing=lambda d: True,
        wait_verification=None,
    ).detect_questions()
    assert ("WARN", "检测到验证码，请在浏览器中手动完成...") in logs_of(sess)
    assert ("OK", "探测完成，共 1 题（1 单选）") in logs_of(sess)


def test_no_record_text_can_be_turned_off(session):
    sess, _ = session
    sess.set_field("no_record_text", False)
    assert sess.no_record_text is False
    sess.set_field("no_record_text", 1)
    assert sess.no_record_text is True


# ====================================================== 运行循环（步骤 3）


class FakeRound:
    def __init__(self, index, outcome, message):
        self.index = index
        self.outcome = outcome
        self.message = message


class FakeHistory:
    """够用的历史库替身。``deserialize_weight_config`` 必须是类方法 ——
    被测代码走的是 ``type(db).deserialize_weight_config(prev)``。"""

    def __init__(self, prev=None, find_error=None):
        self.prev = prev
        self.find_error = find_error
        self.closed = False
        self.queries: list[str] = []

    def find_resumable_run(self, url):
        if self.find_error:
            raise self.find_error
        self.queries.append(url)
        return self.prev

    def resume_progress(self, run_id):
        """v4.1 续传口径：替身直接读 prev 行的收尾计数（无逐份行时的回退路径）。"""
        prev = self.prev or {}
        return int(prev.get("success_count", 0)), int(prev.get("fail_count", 0))

    @classmethod
    def deserialize_weight_config(cls, prev):
        return dict((prev or {}).get("_restored", {}))

    def close(self):
        self.closed = True


def resumable(done=2, planned=5, restored=None, failed=0):
    prev = {"id": 7, "status": "interrupted", "success_count": done,
            "fail_count": failed,
            "total_submissions": planned, "started_at": "2026-09-20T10:00:00"}
    if restored:
        prev["_restored"] = restored
    return prev


def make_runner(tmp_path, *, rounds=(), run_error=None, prev=None,
                find_error=None, confirm=True, history=True):
    sess = RunSession(paths=SessionPaths(str(tmp_path)),
                      availability=Availability(config_io=True, history=history,
                                                qr=False, selenium=False))
    calls: dict = {}
    db = FakeHistory(prev=prev, find_error=find_error)

    def run_batch(url, total, **kw):
        calls["url"], calls["total"] = url, total
        calls.update(kw)
        state = kw["state"]
        for r in rounds:
            # 真引擎会在 run_batch 里更新计数，替身也得更新，否则进度与收尾
            # 断言测的就不是同一条数据通路
            if r.outcome == "success":
                state.mark_success()
            elif r.outcome in ("failed", "error"):
                state.mark_failure()
            elif r.outcome == "unknown":
                state.mark_unknown()
            state.current_attempt = r.index
            kw["on_round"](r)
        if run_error:
            raise run_error

    svc = WebService(sess, create_driver=None, detect_questions=None,
                     decode_qr=None, history_db_cls=lambda path: db,
                     confirm=lambda title, msg: confirm, run_batch_fn=run_batch)
    return sess, svc, calls, db


def test_start_run_without_a_url_is_rejected_before_any_thread(tmp_path):
    sess, svc, calls, _db = make_runner(tmp_path)
    with pytest.raises(ValidationError, match="URL"):
        svc.start_run()
    assert calls == {}
    assert sess.running is False


def test_start_run_without_a_probe_result_falls_back_to_equal_weights(tmp_path):
    sess, svc, calls, _db = make_runner(tmp_path)
    sess.set_field("url", "https://x.test/s")
    sess.set_field("count", 3)
    svc.start_run()
    assert svc.wait_for_run(5)
    assert calls["total"] == 3
    assert any(t == "WARN" and "等权重随机" in x for t, x in logs_of(sess))
    assert sess.running is False


def test_start_run_hands_the_engine_the_same_arguments_tk_does(tmp_path):
    sess, svc, calls, _db = make_runner(tmp_path)
    sess.set_field("url", "https://x.test/s")
    sess.set_field("count", 4)
    sess.set_field("browser", "chrome")
    sess.set_field("use_uc", True)
    sess.set_field("no_record_text", True)
    svc.start_run()
    assert svc.wait_for_run(5)
    state = calls["state"]
    assert calls["url"] == state.survey_url == "https://x.test/s"
    assert state.browser == "chrome" and state.use_uc is True
    assert state.no_record_text is True
    assert state.total_target == 4 and state.attempts_cap == 4
    assert state.resume_start_idx == 1
    assert calls["error_suffix"].startswith("Web ·")
    assert callable(calls["stop_check"]) and callable(calls["log"])


def test_manual_submit_flows_from_the_form_into_the_engine(tmp_path):
    """v4.1 人工提交：表单开关 → RunState → run_batch 参数，一条线全通。

    它是 v3.3 已知限制里唯一记成「待办，不是取舍」的那条：CLI 有 --manual-submit，
    Web 控制台却没有入口 —— 后端整条链一直在，缺的就是这段接线（与当年"扫码
    没有按钮"同一个形状）。默认必须与 CLI 同一默认（关）。
    """
    sess, svc, calls, _db = make_runner(tmp_path)
    assert sess.manual_submit is False
    sess.set_field("url", "https://x.test/s")
    sess.set_field("count", 2)
    sess.set_field("manual_submit", True)
    assert sess.manual_submit is True
    svc.start_run()
    assert svc.wait_for_run(5)
    assert calls["manual_submit"] is True
    assert calls["state"].manual_submit is True
    # 开跑横幅要把这件事说出来 —— 等 180s 的人需要先知道自己在等什么
    assert any(t == "WARN" and "人工提交" in x for t, x in logs_of(sess))


def test_manual_submit_field_coerces_like_the_other_booleans(tmp_path):
    sess, _svc, _calls, _db = make_runner(tmp_path)
    sess.set_field("manual_submit", 1)
    assert sess.manual_submit is True
    sess.set_field("manual_submit", 0)
    assert sess.manual_submit is False


def test_quota_field_coerces_like_the_other_booleans(tmp_path):
    sess, _svc, _calls, _db = make_runner(tmp_path)
    sess.set_field("quota", 1)
    assert sess.quota is True
    sess.set_field("quota", 0)
    assert sess.quota is False


def test_quota_flows_into_the_engine_and_implies_target_success(tmp_path):
    """v4.2 配额调度：开关 → 引擎 kwargs（quota_mode + 隐含 target_success），并留横幅。"""
    sess, svc, calls, _db = make_runner(tmp_path)
    sess.set_field("url", "https://x.test/s")
    sess.set_field("count", 5)
    sess.set_field("quota", True)
    svc.start_run()
    assert svc.wait_for_run(5)
    assert calls["quota_mode"] is True, "配额开关必须真传进引擎"
    assert calls["target_success"] is True, "C1 语义：-n 是目标成功份数，跑到达成"
    assert any(t == "WARN" and "配额调度" in x for t, x in logs_of(sess))


def test_quota_off_keeps_the_default_engine_call(tmp_path):
    """不开配额：引擎收到的仍是旧契约（quota_mode/target_success 双 False）。"""
    sess, svc, calls, _db = make_runner(tmp_path)
    sess.set_field("url", "https://x.test/s")
    sess.set_field("count", 2)
    svc.start_run()
    assert svc.wait_for_run(5)
    assert calls["quota_mode"] is False
    assert calls["target_success"] is False


def test_round_callbacks_become_log_lines_and_progress(tmp_path):
    sess, svc, _calls, _db = make_runner(tmp_path, rounds=[
        FakeRound(1, "success", "第 1 份已提交"),
        FakeRound(2, "unknown", "结果未知"),
        FakeRound(3, "aborted", "已按请求停止"),
    ])
    sess.set_field("url", "https://x.test/s")
    sess.set_field("count", 3)
    svc.start_run()
    assert svc.wait_for_run(5)
    tagged = logs_of(sess)
    assert any(t == "OK" and "第 1 份已提交" in x for t, x in tagged)
    assert any(t == "FAIL" and "结果未知" in x for t, x in tagged)
    assert any(t == "WARN" and "已按请求停止" in x for t, x in tagged)
    assert sess.status == "就绪"


def test_the_finish_banner_counts_success_and_failure(tmp_path):
    sess, svc, _calls, _db = make_runner(tmp_path, rounds=[
        FakeRound(1, "success", "ok"), FakeRound(2, "failed", "nope")])
    sess.set_field("url", "https://x.test/s")
    svc.start_run()
    assert svc.wait_for_run(5)
    texts = [x for _, x in logs_of(sess)]
    assert any("执行结束 — 成功 1  ·  失败 1" in t for t in texts)


def test_unknown_outcomes_get_their_own_statistic_line(tmp_path):
    def run_batch(url, total, **kw):
        kw["state"].unknown_count = 2

    sess = RunSession(paths=SessionPaths(str(tmp_path)),
                      availability=Availability(config_io=True))
    sess.set_field("url", "https://x.test/s")
    svc = WebService(sess, create_driver=None, detect_questions=None,
                     decode_qr=None, history_db_cls=None, run_batch_fn=run_batch)
    svc.start_run()
    assert svc.wait_for_run(5)
    assert any(t == "WARN" and "其中 2 次提交结果未知" in x
               for t, x in logs_of(sess))


def test_request_stop_sets_the_flag_the_engine_polls(tmp_path):
    sess, svc, calls, _db = make_runner(tmp_path)
    sess.set_field("url", "https://x.test/s")
    started = threading.Event()
    seen: dict = {}

    def blocking(url, total, **kw):
        seen.update(kw)
        started.set()
        while not kw["stop_check"]():
            threading.Event().wait(0.02)

    svc._run_batch = blocking
    svc.start_run()
    assert started.wait(5)
    svc.request_stop()
    assert svc.wait_for_run(5)
    assert seen["state"].stop_flag is True
    assert any("下一个题目边界" in x for _, x in logs_of(sess))


def test_request_stop_while_idle_does_nothing(tmp_path):
    sess, svc, _calls, _db = make_runner(tmp_path)
    svc.request_stop()
    assert logs_of(sess) == []
    assert sess.status == "就绪"


def test_a_second_start_is_ignored_while_a_batch_is_running(tmp_path):
    sess, svc, calls, _db = make_runner(tmp_path)
    sess.set_field("url", "https://x.test/s")
    sess.set_field("count", 6)
    started = threading.Event()
    entries = []

    def blocking(url, total, **kw):
        started.set()
        entries.append(total)
        while not kw["stop_check"]():
            threading.Event().wait(0.02)

    svc._run_batch = blocking
    svc.start_run()
    assert started.wait(5)
    svc.start_run()                       # 幂等：不该起第二个批次
    svc.request_stop()
    assert svc.wait_for_run(5)
    assert entries == [6]                 # 只进过一次 run_batch


def test_a_crashing_batch_still_finishes_and_reports(tmp_path):
    sess, svc, _calls, _db = make_runner(
        tmp_path, run_error=RuntimeError("driver died"))
    sess.set_field("url", "https://x.test/s")
    svc.start_run()
    assert svc.wait_for_run(5)
    assert any(t == "FAIL" and "driver died" in x for t, x in logs_of(sess))
    assert sess.running is False and sess.status == "就绪"


def test_resume_accepted_moves_the_counters_the_engine_will_use(tmp_path):
    sess, svc, calls, _db = make_runner(tmp_path, prev=resumable(done=2, planned=5))
    sess.set_field("url", "https://x.test/s")
    sess.set_field("count", 5)
    svc.start_run()
    assert svc.wait_for_run(5)
    state = calls["state"]
    assert (state.resume_start_idx, state.run_id, state.success_count) == (3, 7, 2)
    assert state.total_target == 5 and state.attempts_cap == 3
    # 这五个字段散在 if 分支里，历史上正是"漏改一个"就重复提交的地方 ——
    # 光看每个数各自对不够，要把它们之间的等式也钉住。
    assert state.resume_start_idx + state.attempts_cap - 1 == state.total_target
    assert state.total_target - state.success_count == state.attempts_cap
    assert any(t == "OK" and "恢复 Run #7" in x for t, x in logs_of(sess))
    assert any("断点续传启动：从第 3 次尝试" in x for _, x in logs_of(sess))


def test_resume_adds_failed_attempts_to_the_start_index(tmp_path):
    """v4.1：起点必须跳过已烧掉的失败轮，attempts_cap 必须减去 done+fail。

    此前只减 done：上批 done=2/fail=3/planned=10 时恢复后多跑 3 份，新份的
    submission_index 撞上旧失败轮（record_answer 的 INSERT OR REPLACE 覆盖旧
    明细），且 fail_count 不恢复 → 收尾把上批失败数清零。
    """
    sess, svc, calls, _db = make_runner(
        tmp_path, prev=resumable(done=2, planned=10, failed=3))
    sess.set_field("url", "https://x.test/s")
    svc.start_run()
    assert svc.wait_for_run(5)
    state = calls["state"]
    assert (state.resume_start_idx, state.run_id, state.success_count) == (6, 7, 2)
    assert state.fail_count == 3, "上批失败数必须跟着恢复，收尾覆写才不清零"
    assert state.total_target == 10 and state.attempts_cap == 5
    assert state.resume_start_idx + state.attempts_cap - 1 == state.total_target


def test_the_resume_question_names_the_run_and_the_number_it_offers(tmp_path):
    """确认框上那三行是用户唯一的决策依据：批次号、已成交数、要继续的是第几份。

    说错一个数，人点"是"就是在重复提交（"已成功 2 / 5"却从第 2 份继续）。
    """
    sess, svc, _calls, _db = make_runner(
        tmp_path, prev=resumable(done=5, planned=17))
    sess.set_field("url", "https://x.test/s")
    asked: list[tuple[str, str]] = []
    svc._confirm = lambda title, msg: asked.append((title, msg)) or True
    svc.start_run()
    assert svc.wait_for_run(5)
    assert [t for t, _m in asked] == ["断点续传"], "只问一次，问两遍就能给出矛盾答案"
    message = asked[0][1]
    assert "Run #7" in message
    assert "已成功 5 / 17 份" in message
    assert "是否从第 6 次尝试继续" in message


def test_the_resume_query_uses_the_same_500_char_key_the_table_stores(tmp_path):
    """runs 表那列是截断到 500 存的，查询侧不跟着截 = 长 URL 的批次永远查不到，
    症状是**静默不续传**（比报错难发现得多）。"""
    long_url = "https://x.test/s" + "?k" * 600
    sess, svc, _calls, db = make_runner(tmp_path, prev=resumable(done=2, planned=5))
    sess.set_field("url", long_url)
    svc.start_run()
    assert svc.wait_for_run(5)
    assert db.queries == [long_url[:500]], db.queries


def test_restoring_weights_at_resume_replaces_instead_of_merging(tmp_path):
    """续传恢复的是**另一份问卷**的权重：残留旧题号等于让上一份静默生效。"""
    cfg_module.WEIGHT_CONFIG[99] = {"type": "single", "weights": [1]}
    sess, svc, _calls, _db = make_runner(
        tmp_path,
        prev=resumable(done=2, planned=5,
                       restored={2: {"type": "single", "weights": [1, 3]}}))
    sess.set_field("url", "https://x.test/s")
    svc.start_run()
    assert svc.wait_for_run(5)
    assert set(cfg_module.WEIGHT_CONFIG) == {2}
    assert sess.weight_texts.get(2) == "1.0000,3.0000"


@pytest.mark.parametrize("decision", [False, "new", True])
def test_resume_preserves_draft_until_decision(tmp_path, decision):
    restored = {1: {"type": "single", "weights": [0.2, 0.8]}}
    sess, svc, calls, _db = make_runner(
        tmp_path, prev=resumable(restored=restored), confirm=decision)
    sess.set_field("url", "https://x.test/s")
    sess.set_questions([{"q": 1, "type": "single", "choices": ["a", "b"]}])
    sess.set_weight_texts({1: "1,0"})
    svc.start_run()
    assert svc.wait_for_run(5)
    if decision is False:
        assert not calls and sess.weight_texts[1] == "1,0"
    elif decision == "new":
        assert calls["state"].run_id is None
        assert calls["weight_config"][1]["weights"] == [1, 0]
    else:
        assert calls["state"].run_id == 7 and calls["weight_config"] == restored


def test_resume_rebuilds_the_table_when_nothing_was_detected(tmp_path):
    """没探测过就续传：桌面版按上次的权重反构出表格行，webui 此前只写文本。

    表是按 ``session.questions`` 渲染的，文本因此没有归宿 —— 而确认框那句
    "✅ 上次权重已自动恢复到表格，可在配置区检查 / 修改后再启动"讲的正是这张表。
    """
    restored = {1: {"type": "single", "weights": [0.2, 0.3, 0.5]},
                2: {"type": "scale", "scale": 5,
                    "weights": [1, 2, 3, 4, 5]}}
    sess, svc, _calls, _db = make_runner(
        tmp_path, prev=resumable(restored=restored))
    sess.set_field("url", "https://x.test/s")
    svc.start_run()
    assert svc.wait_for_run(5)
    assert [q["q"] for q in sess.questions] == [1, 2], "表上必须真的长出行"
    assert [r["text"] for r in sess.table_rows()] == [
        "0.2000,0.3000,0.5000", "1.0000,2.0000,3.0000,4.0000,5.0000"]


def test_resume_keeps_a_detected_table_and_only_syncs_the_rows_it_has(tmp_path):
    """已探测：以探测到的结构为准，只把有行的题号刷上权重（与桌面版同一条判据）。"""
    restored = {1: {"type": "single", "weights": [0.2, 0.8]},
                9: {"type": "single", "weights": [0.5, 0.5]}}
    sess, svc, _calls, _db = make_runner(
        tmp_path, prev=resumable(restored=restored))
    sess.set_field("url", "https://x.test/s")
    sess.set_questions([{"q": 1, "type": "single", "choices": ["a", "b"]}])
    svc.start_run()
    assert svc.wait_for_run(5)
    assert [q["q"] for q in sess.questions] == [1], "不许把探测结果换成反构表"
    assert sess.weight_texts[1] == "0.2000,0.8000"
    assert 9 not in sess.weight_texts, "表上没有第 9 题就不该凭空造出一个孤儿键"


def test_resume_lookup_failure_cancels_start(tmp_path):
    sess, svc, calls, _db = make_runner(tmp_path, find_error=RuntimeError("db is locked"))
    sess.set_field("url", "https://x.test/s")
    svc.start_run()
    assert not calls and not sess.running
    assert any(t == "WARN" and "检查可恢复批次失败" in x for t, x in logs_of(sess))


def test_no_resumable_batch_means_no_question_asked(tmp_path):
    asked: list = []
    sess, svc, _calls, _db = make_runner(tmp_path)
    sess.set_field("url", "https://x.test/s")
    svc._confirm = lambda title, msg: asked.append(title) or False
    svc.start_run()
    assert svc.wait_for_run(5)
    assert asked == []


def test_a_fully_done_or_zero_done_batch_is_not_offered(tmp_path):
    for prev in (resumable(done=0, planned=5), resumable(done=5, planned=5),
                 resumable(done=6, planned=5)):
        sess, svc, calls, _db = make_runner(tmp_path, prev=prev)
        sess.set_field("url", "https://x.test/s")
        asked: list = []
        svc._confirm = lambda title, msg, _a=asked: _a.append(title) or False
        svc.start_run()
        assert svc.wait_for_run(5)
        assert asked == []
        assert calls["state"].resume_start_idx == 1


def test_the_history_connection_is_cached_and_closed(tmp_path):
    sess, svc, _calls, db = make_runner(tmp_path)
    assert svc.get_db() is db
    assert svc.get_db() is db                 # 第二次不该再构造（迁移含全表扫描）
    svc.close_db()
    assert db.closed is True
    assert svc._db_cached is None


def test_a_history_db_that_cannot_open_degrades_to_a_warning(tmp_path):
    sess, svc, _calls, _db = make_runner(tmp_path)

    def boom(_path):
        raise OSError("locked")

    svc._history_db_cls = boom
    assert svc.get_db() is None
    assert any(t == "WARN" and "数据库打开失败" in x for t, x in logs_of(sess))
    sess.set_field("url", "https://example.invalid/form")
    with pytest.raises(ValidationError, match="不能核对"):
        svc.start_run()
    assert not _calls and not sess.running


def test_closing_an_already_closed_db_is_quiet(tmp_path):
    sess, svc, _calls, _db = make_runner(tmp_path)
    svc.close_db()
    assert logs_of(sess) == []


def test_history_unavailable_means_no_resume_prompt_at_all(tmp_path):
    sess, svc, _calls, db = make_runner(tmp_path, prev=resumable(), history=False)
    sess.set_field("url", "https://x.test/s")
    svc.start_run()
    assert svc.wait_for_run(5)
    assert db.closed is False                 # 根本没打开过
    assert not any("续传" in x for _, x in logs_of(sess))


def test_wait_for_run_without_a_thread_is_already_done(tmp_path):
    sess, svc, _calls, _db = make_runner(tmp_path)
    assert svc.wait_for_run(1) is True


def test_sync_progress_before_any_run_is_a_noop(tmp_path):
    sess, svc, _calls, _db = make_runner(tmp_path)
    svc._sync_progress()
    assert sess.total_rounds == 0


def test_build_weight_config_pushes_parse_warnings_into_the_log(tmp_path):
    sess, svc, _calls, _db = make_runner(tmp_path)
    sess.set_questions([{"q": 1, "type": "single", "choices": ["a", "b"]}])
    sess.set_weight_texts({1: "1,2,3"})
    with pytest.raises(ValidationError, match="与选项数 2 不符"):
        svc.build_weight_config()


def test_a_whole_survey_reaches_the_parser_with_every_row_it_should(tmp_path):
    """13 题混排走一遍权重表：逐题的规则由 ``tests/test_weight_text.py`` 钉，
    这一条钉的是**接线** —— 题号、顺序、锚点、以及"留空的那题不进 cfg"。

    来历：这条原来是桌面版与 webui 的整卷对拍（``test_weight_parser_parity.py``）。
    桌面版退役后对岸没有了，但"Q3 留空所以只有 12 题进引擎"这类结论必须继续有人钉 ——
    少一题不会报错，只会让那题从此等权重随机。
    """
    questions = [
        {"q": 1, "type": "single", "title": "浏览器", "choices": ["Edge", "Chrome"]},
        {"q": 2, "type": "multi", "title": "功能", "choices": ["a", "b", "c"]},
        {"q": 3, "type": "dropdown", "title": "城市", "choices": ["北京", "上海", "广州"]},
        {"q": 4, "type": "scale", "title": "满意度", "scale": 5},
        {"q": 5, "type": "text", "title": "姓名", "field": "name"},
        {"q": 6, "type": "text", "title": "手机", "field": "phone"},
        {"q": 7, "type": "text", "title": "邮箱", "field": "email"},
        {"q": 8, "type": "matrix", "title": "频率", "rows": ["1", "2"],
         "cols": ["a", "b", "c"]},
        {"q": 9, "type": "matrix_multi", "title": "关注点", "rows": ["1", "2"],
         "cols": ["a", "b"]},
        {"q": 10, "type": "scale", "title": "推荐度", "scale": 10, "scale_min": 0},
        {"q": 11, "type": "text", "title": "公司"},
        {"q": 12, "type": "single", "title": "性别", "choices": ["男", "女"]},
        {"q": 13, "type": "sort", "title": "排序", "items": ["3", "1", "2"]},
    ]
    texts = {1: "0.5,0.5", 2: "0.2,0.3,0.5", 3: "", 4: "5", 5: "张三,李四",
             6: "13800000000", 7: "", 8: "1:0.2,0.3,0.5", 9: "",
             10: ",".join(["1"] * 11), 11: "", 12: "0.9,0.1", 13: "3,1,2"}
    sess, svc, _calls, _db = make_runner(tmp_path)
    sess.set_questions(questions)
    sess.set_weight_texts(texts)

    cfg = svc.build_weight_config()
    assert sorted(cfg) == [1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13], \
        "留空的 Q3 不进 cfg（交等权重分支），其余 12 题一个都不能少"
    assert all("anchor" in entry for entry in cfg.values()), "每题都该带锚点"
    assert cfg[1]["weights"] == [0.5, 0.5]
    assert cfg[10]["weights"] == [1.0] * 11, "0~10 是 11 格"
    assert cfg[13]["order"] == ["3", "1", "2"], "排序存的是选项标签，不是题号"
    # 矩阵存的是**写下来的那些行**：Q8 只写了第 1 行，第 2 行留给引擎的等权重分支；
    # Q9 整题留空，于是只有结构（rows/cols）没有行权重。
    assert set(cfg[8]["row_weights"]) == {"1"}
    assert not cfg[9].get("row_weights")


def test_a_history_db_that_cannot_be_closed_still_says_so(tmp_path):
    sess, svc, _calls, db = make_runner(tmp_path)
    assert svc.get_db() is db            # 先真的缓存上，否则 close_db 是空操作

    def boom():
        raise OSError("still writing")

    db.close = boom
    svc.close_db()
    assert any(t == "WARN" and "关闭历史库失败" in x for t, x in logs_of(sess))


def test_a_corrupt_weight_snapshot_does_not_swallow_the_resume_question(tmp_path):
    """损坏快照必须保留取消入口。"""

    class BrokenHistory(FakeHistory):
        @classmethod
        def deserialize_weight_config(cls, prev):
            raise ValueError("json is corrupt")

    sess = RunSession(paths=SessionPaths(str(tmp_path)),
                      availability=Availability(config_io=True, history=True))
    asked: list = []
    svc = WebService(sess, create_driver=None, detect_questions=None,
                     decode_qr=None, history_db_cls=lambda p: BrokenHistory(
                         prev=resumable()),
                     confirm=lambda title, msg: asked.append(title) or False,
                     run_batch_fn=lambda *a, **k: None)
    sess.set_field("url", "https://x.test/s")
    svc.start_run()
    assert svc.wait_for_run(5)
    assert asked == ["断点续传"]
    assert any("已取消启动" in x for _, x in logs_of(sess))


# ================================================================== 历史记录
#
# 真 SQLite 落在 tmp 下。这里钉的是 webui 这一侧的读与删；CSV 的**格式**契约在
# tests/test_history_export.py（两个宿主共用那份），所以这里只验"导出这条路径
# 真的用了它"，不重复逐列断言。

from src.history import SubmissionHistory  # noqa: E402


@pytest.fixture()
def hist(tmp_path):
    db = SubmissionHistory(str(tmp_path / "data" / "history.db"))
    yield db
    db.close()


def _with_db(session, db):
    sess, _rec = session
    return sess, make_service(sess, history_db_cls=lambda _path: db)


def _seed(db, url="https://x.test/s", *, days_ago=0, text="张三"):
    rid = db.start_run(url, 2, "edge", False)
    db.record_answer(rid, 1, 1, "single", [0], None, 100)
    db.record_answer(rid, 1, 2, "text", None, text, 200)
    db.finish_run(rid, 2, 0, 5.0)
    if days_ago:
        db._execute("UPDATE runs SET started_at = datetime('now', ?) WHERE id=?",
                    (f"-{days_ago} days", rid))
    return rid


def test_history_lists_runs_and_carries_the_whole_library_stats(hist, session) -> None:
    sess, svc = _with_db(session, hist)
    old = _seed(hist, "https://x.test/old")
    new = _seed(hist, "https://x.test/new")

    runs = svc.history_runs(limit=10)
    assert [int(r["id"]) for r in runs] == [new, old], "最新在前，一行都不能少"
    assert runs[0]["survey_url"] == "https://x.test/new"
    stats = svc.history_stats()
    assert (stats["total_runs"], stats["total_success"]) == (2, 4)

    answers = svc.history_answers(new)
    assert [a["question_number"] for a in answers] == [1, 2]
    assert answers[1]["text_answer"] == "张三"


def test_history_reads_are_empty_rather_than_raising_when_there_is_no_db(
    session
) -> None:
    """没装 src.history 时界面照常开，只是历史是空的。"""
    svc = make_service(session[0], history_db_cls=None)
    assert svc.history_runs() == []
    assert svc.history_stats() == {}
    assert svc.history_answers(1) == []


def test_history_limit_is_clamped_so_one_page_cannot_ask_for_the_whole_db(
    hist, session
) -> None:
    """SQLite 本地读很快，但界面还没有分页控件 —— 别让 URL 参数变成无上限拉取。"""
    sess, svc = _with_db(session, hist)
    for _ in range(3):
        _seed(hist)
    assert len(svc.history_runs(limit=0)) == 1
    assert len(svc.history_runs(limit=999999)) == 3
    assert len(svc.history_runs(limit=2)) == 2


def test_export_returns_the_shared_csv_with_a_bom(hist, session) -> None:
    """BOM 不是装饰：没有它，Excel 双击打开就是一屏乱码（桌面版也带）。"""
    from src.history_export import RUNS_HEADER

    sess, svc = _with_db(session, hist)
    _seed(hist)
    name, data = svc.history_export("runs")

    assert name == "history_runs.csv"
    assert data.startswith(b"\xef\xbb\xbf")
    assert data.decode("utf-8-sig").splitlines()[0] == ",".join(RUNS_HEADER)


def test_export_of_answers_reaches_across_every_run(hist, session) -> None:
    sess, svc = _with_db(session, hist)
    _seed(hist, "https://x.test/a")
    _seed(hist, "https://x.test/b")
    _name, data = svc.history_export("answers")
    text = data.decode("utf-8-sig")
    assert text.count("张三") == 2, "两批 × 每批一条填空答案，一批都不能漏"
    assert len(text.strip().splitlines()) == 5, "表头 + 2 批 × 2 题"


def test_export_of_a_page_controlled_value_still_passes_the_injection_guard(
    hist, session
) -> None:
    """导出这条路径必须真的过防护 —— 只测 csv_safe 的话，漏调一次也是绿的。"""
    sess, svc = _with_db(session, hist)
    _seed(hist, "=cmd|'/C calc'!A0")
    _name, data = svc.history_export("runs")
    assert "'=cmd|'/C calc'!A0" in data.decode("utf-8-sig")


def test_an_unknown_export_kind_is_a_validation_error_not_a_500(
    hist, session
) -> None:
    sess, svc = _with_db(session, hist)
    for bad in ("", "runs;drop", "../../etc/passwd"):
        with pytest.raises(ValidationError):
            svc.history_export(bad)


def test_export_without_the_history_module_says_so(hist, session) -> None:
    svc = make_service(session[0], history_db_cls=None)
    with pytest.raises(ValidationError, match="src.history"):
        svc.history_export("runs")


# ------------------------------------------------------- 清理：一次性确认凭据


def test_purge_preview_deletes_nothing_and_hands_back_a_token(hist, session) -> None:
    sess, svc = _with_db(session, hist)
    _seed(hist, days_ago=9)
    _seed(hist, days_ago=1)

    preview = svc.purge_preview()

    assert preview["days"] == 7 and preview["count"] == 1
    assert preview["token"], "没有凭据就没法走第二步"
    assert len(svc.history_runs(limit=10)) == 2, "预览阶段一条都不许少"


def test_purge_confirm_deletes_exactly_what_the_preview_counted(hist, session) -> None:
    sess, svc = _with_db(session, hist)
    _seed(hist, days_ago=9)
    keep = _seed(hist, days_ago=1)

    removed = svc.purge_confirm(svc.purge_preview()["token"])

    assert removed == 1
    assert [int(r["id"]) for r in svc.history_runs()] == [keep]
    assert any("已清理 1 条" in row["text"] for row in sess.log_lines), \
        "删了多少必须说出来，否则用户只能猜"


def test_a_stolen_or_typed_in_token_never_deletes(hist, session) -> None:
    sess, svc = _with_db(session, hist)
    _seed(hist, days_ago=9)

    for bad in ("", "guess", "x" * 64):
        with pytest.raises(ValidationError):
            svc.purge_confirm(bad)
    assert len(svc.history_runs()) == 1, "错 token 一条都不该删"


def test_a_token_is_single_use_so_a_replayed_request_cannot_double_delete(
    hist, session
) -> None:
    """重放同一个 token 会二次删除，而第二次删的是"之后又满 7 天"的那批 ——
    症状是很久以后才发现少记录，几乎查不到根因。"""
    sess, svc = _with_db(session, hist)
    _seed(hist, days_ago=9)
    token = svc.purge_preview()["token"]

    assert svc.purge_confirm(token) == 1
    _seed(hist, days_ago=9)
    with pytest.raises(ValidationError, match="用过"):
        svc.purge_confirm(token)
    assert len(svc.history_runs()) == 1, "重放不该把新灌进去的那批删掉"


def test_a_new_preview_retires_the_previous_token(hist, session) -> None:
    """同一时刻只留一张待确认凭据：两张同时有效的话，点旧的那张会删掉
    新预览没算过的东西。反过来，被拒的旧 token 不该把新的那张一起毁掉 ——
    两个标签页各点一次「清理」是很自然的动作。"""
    sess, svc = _with_db(session, hist)
    _seed(hist, days_ago=9)
    first = svc.purge_preview()["token"]
    second = svc.purge_preview()["token"]

    assert first != second
    with pytest.raises(ValidationError):
        svc.purge_confirm(first)
    assert svc.purge_confirm(second) == 1


def test_purge_without_the_history_module_says_so(session) -> None:
    svc = make_service(session[0], history_db_cls=None)
    with pytest.raises(ValidationError, match="src.history"):
        svc.purge_preview()
    with pytest.raises(ValidationError, match="src.history"):
        svc.purge_confirm("whatever")


# ------------------------------------------------- 历史库坏掉时的降级路径
#
# 这些分支是刻意写的（读不出就给空表 + 一句 FAIL，而不是让整页 500），
# 但"写了"不等于"对"：不测的话，谁把 return [] 改成 raise 也没人知道。

class _RaisingHistory:
    """每个方法都炸的历史库替身。``skip_answers`` 让整库明细单独炸。"""

    def __init__(self, *, runs=None, skip_answers=()):
        self._runs = list(runs or [])
        self._skip = set(skip_answers)

    def query_runs(self, limit=50, status=None):
        return self._runs

    def export_runs(self):
        return self._runs

    def export_answers(self):
        if self._skip:
            raise OSError("database disk image is malformed")
        return [{"run_id": 1, "submission_index": 1, "question_number": 1,
                 "question_type": "single", "options_selected": "[0]",
                 "text_answer": None, "elapsed_ms": 5, "created_at": "t"}]

    def query_answers(self, run_id, limit=5000):
        if run_id in self._skip:
            raise OSError("database disk image is malformed")
        return [{"run_id": run_id, "submission_index": 1, "question_number": 1,
                 "question_type": "single", "options_selected": "[0]",
                 "text_answer": None, "elapsed_ms": 5, "created_at": "t"}]

    def stats_summary(self):
        raise OSError("database disk image is malformed")

    def count_runs_older_than(self, days):
        raise OSError("database disk image is malformed")

    def purge_old(self, days_older_than):
        raise OSError("database disk image is malformed")


def _raising_service(session, db):
    sess, _rec = session
    return sess, make_service(sess, history_db_cls=lambda _path: db)


def test_a_malformed_db_empties_the_lists_and_says_so_instead_of_500(
    session
) -> None:
    sess, svc = _raising_service(session, _RaisingHistory(
        runs=[{"id": 1, "status": "finished"}]))
    assert svc.history_stats() == {}
    assert [r["id"] for r in svc.history_runs()] == [1]
    assert any("全库统计" in row["text"] and row["tag"] == "FAIL"
               for row in sess.log_lines), "降级必须留痕，否则用户以为库是空的"


def test_export_answers_failing_wholesale_is_a_readable_error(session) -> None:
    """整库明细一条查询拿全（取代 N+1）之后，"某一批读不动跳过"这个容错不复存在：
    读不动就是整份导出失败 —— 走统一报错，比静默缺行诚实。"""
    db = _RaisingHistory(runs=[{"id": 1}, {"id": 2}], skip_answers={2})
    _sess, svc = _raising_service(session, db)
    with pytest.raises(ValidationError, match="导出失败"):
        svc.history_export("answers")
    assert any("导出历史记录失败" in row["text"] for row in _sess.log_lines)


def test_an_export_that_cannot_even_list_runs_is_a_readable_error(session) -> None:
    class _NoRuns(_RaisingHistory):
        def export_runs(self):
            raise OSError("locked")

    sess, svc = _raising_service(session, _NoRuns())
    with pytest.raises(ValidationError, match="导出失败"):
        svc.history_export("runs")
    assert any("导出历史记录失败" in row["text"] for row in sess.log_lines)


def test_a_purge_preview_that_blows_up_is_a_readable_error(session) -> None:
    sess, svc = _raising_service(session, _RaisingHistory())
    with pytest.raises(ValidationError, match="预览失败"):
        svc.purge_preview()
    assert any("预览清理范围失败" in row["text"] for row in sess.log_lines)


def test_a_purge_that_fails_mid_way_still_consumes_its_token(session) -> None:
    """删除抛异常时 token 也必须已经花掉。

    抛异常不代表没删 —— 状态未知的时候再给一次"点一下就删"的机会，
    等于把二次删除的门槛降回一次点击。
    """
    db = _RaisingHistory()
    sess, svc = _raising_service(session, db)
    svc._purge_token = "tok-live"

    with pytest.raises(ValidationError, match="清理失败"):
        svc.purge_confirm("tok-live")
    assert svc._purge_token is None
    with pytest.raises(ValidationError, match="无效或已用过"):
        svc.purge_confirm("tok-live")
