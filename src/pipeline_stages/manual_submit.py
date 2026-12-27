"""人工提交（v3.3 ``--manual-submit``）：停在提交按钮前，把"交上去"这一下交给人。

为什么要有这一步：半份问卷一旦交上去就是平台上的一条真实回收记录，**收不回来**。
此前的"先验证再放开"只能跑一份然后读日志 —— 而读到日志时那份已经交了。本模块把
最后那一下点击交回给人：工具照样探测、照样逐题作答、照样跑完三道提交前判据，
只是不自己点提交；人可以在窗口里改任何一格，改完自己点。

与补漏轮（``gap_rescue``）的分工要说清，两者都"等人"但等的东西不同：那边等的是
**我们答不了的题**（人补完，工具点提交）；这里等的是**那一下点击本身**（人看完整份，
人自己点）。两个开关同时打开时是先补答、后交人点提交，顺序天然正确 —— 补漏轮在
Step 7.5，本步在 Step 8 的位置上。

三条不变量：

  1. **成功与否仍走同一套判定**。人点下去之后，判据是 `_wait_until_submit_effect`
     用的那同一个成功信号脚本（URL 变化或强文案），不另立标准 —— 否则"人提交的"
     那份会绕过三态判定，历史与统计就跟自动提交的那份不可比了。
  2. **没人点才是"没交"**。只有点击监听器成功安装、整段等待可读，且没有观察到
     提交点击或页面变化时，超时才返回 ``SUBMIT_FAILED``。监听器没装上、读数失败，
     或已经点过但成功信号没出现，都只能返回 ``SUBMIT_UNKNOWN``。
  3. **停止优先**。等待期间 ``stop_check`` 一置位就抛 ``SubmissionAborted``（不提交、
     不计失败），人工介入锁在 ``finally`` 里必还 —— 与补漏轮同一条红线。
"""

from __future__ import annotations

import time
from typing import Any, Callable

from ..exceptions import (
    TRANSIENT_DOM_EXCEPTIONS,
    SubmissionAborted,
    format_exc_log,
    raise_non_recoverable,
)
from ..interactions._scripts import (
    submit_redirect_veto_script,
    submit_success_detect_script,
)
from ..interactions.submit import SELECTORS as SUBMIT_SELECTORS
from ..models import SUBMIT_FAILED, SUBMIT_SUCCESS, SUBMIT_UNKNOWN, SubmitOutcome
from ..utils import ManualHoldLock

# 等人的上限。比补漏轮的 300s 短一档：那边要"在一张读不懂的表单里找到题并答完"，
# 这里只是"看一眼、必要时改两格、点一下"。
MANUAL_SUBMIT_TIMEOUT: float = 180.0

_POLL: float = 1.0          # 轮询片；一次 execute_script + 一次 current_url
_PROGRESS_EVERY: float = 30.0   # 进度行节奏：每秒一条会把运行日志埋掉

# 只滚动不点击。选择器沿用 ``interactions.submit.SELECTORS``（同一份单一真相），
# 认不到按钮不算错：人自己能在页面上看到提交键，我们只是把它送到眼前。
_SCROLL_SUBMIT_JS = """
var sels = arguments[0];
for (var i = 0; i < sels.length; i++) {
    var btn = null;
    try { btn = document.querySelector(sels[i]); } catch (_) {}
    if (!btn) continue;
    try { btn.scrollIntoView({behavior: 'instant', block: 'center'}); } catch (_) {}
    return true;
}
return false;
"""

# 人工提交与自动提交最大的区别是“点击可能已经发生，但成功信号没出现”。因此等待前
# 先装一个捕获阶段监听器，只记录提交控件点击/表单提交，绝不代替人点击。监听器与
# 读数都失败时不能证明“没人点”，超时只能落 UNKNOWN。
_ARM_SUBMIT_WATCH_JS = r"""
var sels = arguments[0];
window.__wjxManualSubmitClicked = false;
var fields = arguments[1] || {};
var snapshot = null;
if (window.__wjxEndManualWatch) window.__wjxEndManualWatch();
function capture() {
    window.__wjxManualSubmitClicked = true;
    snapshot = {};
    for (var q of Object.keys(fields)) {
        if (!/^\d+$/.test(q)) continue;
        var key = 'q' + q, kind = fields[q];
        var named = Array.from(document.getElementsByName(key));
        if (kind === 'text') {
            var inputs = named.length ? named : [document.getElementById(key)];
            if (inputs.length === 1 && inputs[0] && !inputs[0].disabled &&
                inputs[0].matches('textarea,input[type="text"],input[type="tel"],input[type="email"],input[type="number"]')) {
                snapshot[q] = inputs[0].value;
            }
            continue;
        }
        if (kind === 'dropdown') {
            if (named.length !== 1 || !named[0].matches('select:not([multiple]):enabled')) continue;
            var value = named[0].value;
            if (/^-?\d+$/.test(value)) snapshot[q] = [Number(value)];
            else if (allowText) snapshot[q] = value;
            continue;
        }
        var matrix = kind === 'matrix' || kind === 'matrix_single';
        var nodes = matrix ? Array.from(document.querySelectorAll(
            'input[type="radio"][name^="' + key + '_"]')) :
            named.filter(el => el.type === (kind === 'multi' ? 'checkbox' : 'radio'));
        if (!nodes.length || nodes.some(el => el.disabled)) continue;
        var chosen = nodes.filter(el => el.checked);
        if (chosen.some(el => !/^-?\d+$/.test(el.value))) continue;
        if (matrix && (new Set(nodes.map(el => el.name)).size !== chosen.length ||
                       chosen.some(el => !/^q\d+_\d+$/.test(el.name)))) continue;
        snapshot[q] = chosen.map(el => Number(el.value));
    }
}
var allowText = !!arguments[2];
function _wjxManualSubmitTarget(el) {
    if (!el || el.nodeType !== 1) return false;
    for (var i = 0; i < sels.length; i++) {
        try { if (el.matches(sels[i])) return true; } catch (_) {}
    }
    var txt = ((el.value || el.textContent || '') + '').replace(/\\s+/g, '').trim();
    return txt === '提交' || txt === '确认提交' || txt === '提交问卷' || txt === 'Submit';
}
function watchClick(ev) {
    var el = ev.target;
    while (el && el !== document.body && el !== document.documentElement) {
        if (_wjxManualSubmitTarget(el)) {
            capture();
            return;
        }
        el = el.parentElement;
    }
}
document.addEventListener('click', watchClick, true);
document.addEventListener('submit', capture, true);
window.__wjxEndManualWatch = function () {
    document.removeEventListener('click', watchClick, true);
    document.removeEventListener('submit', capture, true);
    delete window.__wjxEndManualWatch;
    return snapshot;
};
return true;
"""
_READ_SUBMIT_CLICKED_JS = """
return !!(window.__wjxManualSubmitClicked === true);
"""


def _submitted(driver: Any, base_url: str | None, success_js: str,
               veto_js: str) -> tuple[bool, bool]:
    """返回 ``(是否确认成功, 是否观察到提交动作/页面变化)``。

    URL 变化先过负向信号否决；被否决时不是成功，但“页面已经动过”必须留下来，
    超时才能判 UNKNOWN，而不是谎称没人点提交。
    """
    try:
        cur = driver.current_url
    except TRANSIENT_DOM_EXCEPTIONS:
        # 点击瞬间页面正在跳转，这一轮读不到；下一轮再问
        return False, False
    page_changed = base_url is not None and cur != base_url
    if page_changed:
        try:
            if bool(driver.execute_script(success_js)):
                return True, True
            vetoed = bool(driver.execute_script(veto_js))
            return (not vetoed), True
        except TRANSIENT_DOM_EXCEPTIONS:
            return False, True
        except Exception as _e:
            raise_non_recoverable(_e)
            print("  " + format_exc_log(
                _e, action="人工提交：读提交效果", recovery="下一轮再问（不因此判失败）",
            ))
            return False, True
    try:
        return bool(driver.execute_script(success_js)), False
    except TRANSIENT_DOM_EXCEPTIONS:
        return False, False
    except Exception as _e:
        raise_non_recoverable(_e)
        print("  " + format_exc_log(
            _e, action="人工提交：读提交效果", recovery="下一轮再问（不因此判失败）",
        ))
        return False, False


def _submit_clicked(driver: Any) -> bool | None:
    """读点击监听器；``None`` 表示读数不可信，不能据此证明“没人点”。"""
    try:
        return bool(driver.execute_script(_READ_SUBMIT_CLICKED_JS))
    except TRANSIENT_DOM_EXCEPTIONS:
        return None
    except Exception as exc:
        raise_non_recoverable(exc)
        return None


def wait_for_manual_submit(
    driver: Any,
    lock: ManualHoldLock,
    *,
    stop_check: Callable[[], bool] | None = None,
    timeout: float = MANUAL_SUBMIT_TIMEOUT,
    history_db: Any = None,
    run_id: int | None = None,
    submission_index: int | None = None,
    no_record_text: bool = True,
) -> SubmitOutcome:
    """停在提交按钮前等人工点；返回**与自动提交同一种**三态结果。

    :return: ``SUBMIT_SUCCESS`` 观察到提交效果；``SUBMIT_FAILED`` 只有在点击监听器
             正常工作、且没有观察到任何提交动作时，超时才表示“这一份没有交出去”；
             其余不确定情况返回 ``SUBMIT_UNKNOWN``
    :raises SubmissionAborted: ``stop_check`` 置位 —— 不提交也不计失败

    v4.2 全面审查 P1-1：等待开始**之前**抓正文基线。问卷介绍写着"感谢您的参与"
    的卷子，人一个字都没点的时候，旧判据（正文里有强文案）立刻为真 → 空等 0 秒
    就"提交成功"。现在强文案必须相对基线**新出现**才算数（成功容器/URL 变化
    照旧），没人点就等满超时、老实落 SUBMIT_FAILED。
    """
    try:
        base_url: str | None = driver.current_url
    except TRANSIENT_DOM_EXCEPTIONS:
        # 基线拿不到就只靠强文案判定：拿 "" 兜底会让"任何 URL"都算变化，把错误页
        # 判成提交成功 —— 与 _wait_until_submit_effect 同一取舍。
        base_url = None
    try:
        _text_val = driver.execute_script(
            "return (document.body && document.body.innerText) || '';"
        )
    except TRANSIENT_DOM_EXCEPTIONS:
        _text_val = None
    base_text: str | None = None if _text_val is None else str(_text_val)
    success_js = submit_success_detect_script(base_text)
    veto_js = submit_redirect_veto_script()
    watch_armed = False
    fields: dict[str, str] = {}
    if history_db is not None and run_id is not None and submission_index is not None:
        try:
            fields = history_db.manual_fields(run_id, submission_index, no_record_text)
        except Exception as exc:
            raise_non_recoverable(exc)
            print("    [人工提交] 无法读取题目清单，保留填写时记录")
    try:
        watch_armed = bool(driver.execute_script(
            _ARM_SUBMIT_WATCH_JS, list(SUBMIT_SELECTORS), fields, not no_record_text
        ))
    except TRANSIENT_DOM_EXCEPTIONS:
        pass
    except Exception as exc:
        raise_non_recoverable(exc)
        print("  " + format_exc_log(
            exc, action="人工提交：安装点击监听器",
            recovery="无法证明是否有人点击，超时将按 UNKNOWN 处理",
        ))
    if not watch_armed:
        print("    [人工提交] 点击监听器未就绪 → 超时只能确认“结果未知”，"
              "不能断言没人提交")
    print("  [人工提交] 已停在提交按钮前 —— 请在窗口里核对（要改的直接改），"
          f"由**你**点提交；最长等 {timeout:.0f}s，停止/Ctrl+C 可取消这一份")
    try:
        driver.execute_script(_SCROLL_SUBMIT_JS, list(SUBMIT_SELECTORS))
    except TRANSIENT_DOM_EXCEPTIONS:
        pass    # 滚不动只是少一步贴心，等待照旧

    lock.acquire()
    waited = 0.0
    next_progress = _PROGRESS_EVERY
    saw_submit_action = False
    click_read_failed = False
    try:
        while True:
            stopping = stop_check is not None and stop_check()
            confirmed, page_changed = _submitted(driver, base_url, success_js, veto_js)
            clicked = _submit_clicked(driver)
            if clicked is None:
                click_read_failed = True
            saw_submit_action = saw_submit_action or page_changed or bool(clicked)
            if confirmed:
                print(f"    [人工提交] 已观察到提交效果（等了 {waited:.0f}s）")
                return SUBMIT_SUCCESS
            if stopping:
                if saw_submit_action or not watch_armed or click_read_failed:
                    print("    收到停止请求，无法排除已经提交，请核对接收记录")
                    return SUBMIT_UNKNOWN
                print("    收到停止请求，这一份不提交")
                raise SubmissionAborted("人工提交等待期间收到停止请求")
            if waited >= timeout:
                if saw_submit_action or not watch_armed or click_read_failed:
                    print(f"    [人工提交] 等满 {timeout:.0f}s，可能已提交但未确认结果 "
                          "→ 计为 UNKNOWN（保守计入失败）")
                    return SUBMIT_UNKNOWN
                print(f"    [人工提交] 等满 {timeout:.0f}s 没有点击 → "
                      "计本轮失败（这一份**没有交出去**，平台上不留记录）")
                return SUBMIT_FAILED
            if waited >= next_progress:
                print(f"    [人工提交] 仍在等你点提交（{waited:.0f}s / {timeout:.0f}s）")
                next_progress += _PROGRESS_EVERY
            time.sleep(_POLL)
            waited += _POLL
    finally:
        lock.release()
        if watch_armed:
            try:
                values = driver.execute_script(
                    "return window.__wjxEndManualWatch ? window.__wjxEndManualWatch() : null;")
                if history_db is not None and fields and isinstance(values, dict) and values:
                    history_db.save_manual_answers(run_id, submission_index, values, no_record_text)
                elif fields and saw_submit_action:
                    print("    [人工提交] 提交时页面不可回读，保留未核实标记")
            except Exception:
                # Never repeat a completed submission because an optional read failed.
                print("    [人工提交] 无法保存页面读数，保留填写时记录")
