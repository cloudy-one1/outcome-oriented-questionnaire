"""第六章整改：_scripts 模块的「最小不变量」单元测试。

设计哲学（参考 Experience 492781）：不对 Selenium 行为做大而全的模拟（那是
test_interaction_submit.py 的 E2E Mock 职责），只对 `_scripts.py` 中每个
脚本生成函数做"结构不变量断言"，保证：
    1. 关键占位符正确替换（q number 出现在 selector 中）
    2. JSON 转义正确（特殊字符不会破坏 JS 语法）
    3. 输出是"形如 JS 语句"的字符串（至少包含 return true/false 关键字）
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile

import pytest

from src.interactions import _relocate as R
from src.interactions import _scripts as S
from src.pipeline_stages import manual_submit as M


# ---------------------------------------------------------------------------
#  choices.click_option_script 结构不变量
# ---------------------------------------------------------------------------
def test_click_option_contains_q_selector_and_return() -> None:
    out = S.click_option_script(q=3, choice=5)
    # v2.6：q / choice 改为 json.dumps 成 JS 字面量，selector 在 JS 运行时拼接，
    # 因此不再出现字面 '#q3_5'，而是拼接表达式 + 两个安全字面量。
    assert "var q = 3;" in out, "题号必须以 JS 字面量注入"
    assert "var choice = 5;" in out, "选项值必须以 JS 字面量注入"
    assert "'#q' + q + '_' + choice" in out, "id selector 的拼接约定未保留"
    # 同题其他选项清理用的 selector；拼接必须发生在 JS 字符串字面量**之外**
    assert """input[name=\"q' + q + '\"]""" in out, (
        "同题其他单选选项清空的 selector 未生成"
    )
    # 反例守卫：写成 document.querySelector("input[name='q' + q + '']") 是**合法 JS**
    # （node --check 过得去），但 '+ q +' 落进了双引号字面量内部，
    # 浏览器会报 "is not a valid selector"。这类语义错误只有真浏览器 E2E 能兜住，
    # —— v2.6 开发过程中正是 E2E 抓到了这里的一次回归。
    assert '"input[name=' not in out, (
        "selector 拼接被写进了双引号字面量内部，运行时是非法 CSS selector"
    )
    assert "return true" in out


def test_click_option_choice_cannot_break_out_of_js_literal() -> None:
    """页面可控的值不得成为 JS 代码 —— 这是本用例存在的唯一理由。

    旧实现把 choice 裸插进 ``value='{choice}'``，带单引号的值即可闭合字符串
    并续接任意表达式。现在走 json.dumps，值只能待在字面量里。
    """
    evil = "1'; alert(1); var x='"
    out = S.click_option_script(q=1, choice=evil)
    assert json.dumps(evil) in out, "choice 必须经 json.dumps 序列化"
    assert "alert(1); var x='''" not in out
    # 未被转义的裸单引号注入点不该再存在（形如 value='...'; alert）
    assert "']; alert(" not in out
    assert "return true" in out


def test_click_option_does_not_double_escape_braces() -> None:
    """JS 里的 {} 转义不应该出现在 f-string 已处理后的输出里。"""
    out = S.click_option_script(q=1, choice=1)
    # 转义前是 {{ behavior: ... }}，转义后应只剩一个 {
    assert "{{behavior" not in out and "}}" not in out.replace("}});", ""), (
        "f-string 双大括号转义残留（应只剩单个大括号）"
    )


# ---------------------------------------------------------------------------
#  choices.click_question_options_script
# ---------------------------------------------------------------------------
def test_click_question_options_injects_json_choices() -> None:
    choices = [1, 3, 5]
    out = S.click_question_options_script(q=7, choices=choices)
    # choices 必须作为 JSON 数组内嵌，便于 JS 直接 `var choices = [...]`
    expected_json = json.dumps(choices)
    assert expected_json in out
    assert "return any_hit" in out


# ---------------------------------------------------------------------------
#  choices.fill_option_blank_script —— 选项自带填空框（"其他____"）
# ---------------------------------------------------------------------------
def test_fill_option_blank_escapes_every_slot() -> None:
    """q / choice / text 三个槽位都必须是 json.dumps 后的字面量。

    text 是**页面可控**的内容（用户在权重表里写的候选词会流经这里），
    choice 来自 DOM 的 value —— 两者都不能被解析成代码。
    """
    text = '"; alert(1); var y="'
    out = S.fill_option_blank_script(q=2, choice=5, text=text)
    assert "var q = 2;" in out
    assert "var choice = \"5\";" in out, "choice 必须序列化成字符串字面量"
    assert json.dumps(text) in out
    assert "return" in out


def test_fill_option_blank_clamps_to_maxlength() -> None:
    """程序赋值不受 maxlength 约束，必须自己截断。

    不截的话"比框更长的文本"会被原样提交，前端看着填好了、服务端按超长拒，
    最终又是一个看不出原因的 unknown。
    """
    out = S.fill_option_blank_script(q=2, choice=5, text="其他原因")
    assert "maxlength" in out
    assert "txt.substring(0, limit)" in out


def test_fill_option_blank_uses_the_shared_locator() -> None:
    """作答侧的定位必须来自共用的那个助手，而不是脚本里再写一遍。"""
    out = S.fill_option_blank_script(q=2, choice=5, text="x")
    assert out.count("function optionBlankInput") == 1, "定位函数被抄了两份"
    assert "optionBlankInput(input)" in out


# ---------------------------------------------------------------------------
#  text.fill_multi_text_script — 多空填空（v4.1 平台 type=9）
# ---------------------------------------------------------------------------
def test_fill_multi_text_injects_slots_via_json() -> None:
    """槽名与文本必须整体经 json.dumps 进脚本，不许走 f-string 拼接。"""
    texts = {"q14_0": "张三", "q14_1": 'he said "hi"'}
    out = S.fill_multi_text_script(q=14, texts=texts)
    payload = json.dumps(
        [{"slot": k, "text": v} for k, v in texts.items()], ensure_ascii=False
    )
    assert payload in out, "逐格载荷必须 json.dumps 序列化"
    assert "getElementById(item.slot)" in out, "逐格定位必须按探测记下的槽名"


def test_fill_multi_text_gates_on_every_box_and_maxlength() -> None:
    """全部写上才返回 true；程序赋值不受 maxlength 约束，必须自己截断。"""
    out = S.fill_multi_text_script(q=14, texts={"q14_0": "a", "q14_1": "b"})
    assert "var allOk = items.length > 0;" in out, "空载荷不许谎报成功"
    assert "if (!(el.value || '').length) allOk = false;" in out, "写空了必须算失败"
    assert "maxlength" in out and "txt.substring(0, limit)" in out


# ---------------------------------------------------------------------------
#  text.fill_text_script — JSON/text 转义正确性（第六章重点）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("dangerous_text", [
    "</script><script>alert(1)</script>",  # HTML/JS 注入尝试
    "引号\"'特殊\\字符\n换行",
    "C:\\Users\\路径",  # Windows 路径反斜杠
    "中文姓名 😀 emoji",
])
def test_fill_text_json_escapes_injection(dangerous_text: str) -> None:
    """填空题的 text 必须经 json.dumps 转义，避免输出语法错误或注入。"""
    out = S.fill_text_script(q=2, text=dangerous_text)
    # Python 侧重新解析 JSON：应该能完整还原（验证我们用 json.dumps）
    injected_json = json.dumps(dangerous_text)
    assert injected_json in out, "text_json 插入必须使用 json.dumps 序列化"
    # 还原值一致
    assert json.loads(injected_json) == dangerous_text
    # 整体仍然返回布尔
    assert "return true" in out


# ---------------------------------------------------------------------------
#  scale.set_scale_script
# ---------------------------------------------------------------------------
def test_set_scale_handles_scale_max_none_vs_int() -> None:
    out_none = S.set_scale_script(q=4, value=3, scale_max=None)
    out_5 = S.set_scale_script(q=4, value=3, scale_max=5)
    # scale_max=None 必须落成 JS 字面量 null。
    # 旧实现落空串得到 `var scaleMax = ;` —— 语法错误，execute_script 直接抛
    # JavascriptException，重试 3 次后该题记为失败。下方 JS 的
    # `if (!scaleMax) scaleMax = items.length` 兜底本来就期望收到 null。
    assert "var scaleMax = null;" in out_none
    assert "var scaleMax = ;" not in out_none
    # 5 → scaleMax = 5（sm = str(int(5)) → "5" → 直接拼到 JS）
    assert "var scaleMax = 5;" in out_5


def test_set_scale_uses_scale_min_for_index() -> None:
    """v2.6：分值→子项下标必须减 scale_min，而不是恒减 1。

    2~10 分的量表里 value=10 是第 9 个子项（下标 8）。旧 JS 写死
    ``var idx = val - 1`` 会点错一格；越界时被 clamp 到最后一格，
    于是"打了 10 分"实际提交的是别的值，且毫无报错。
    """
    out_min2 = S.set_scale_script(q=4, value=10, scale_max=10, scale_min=2)
    assert "var scaleMin = 2;" in out_min2
    assert "var idx = val - scaleMin;" in out_min2
    assert "var idx = val - 1;" not in out_min2
    # scale_min 省略时行为与旧版一致（起点 1）
    out_default = S.set_scale_script(q=4, value=3, scale_max=5)
    assert "var scaleMin = 1;" in out_default
    # scale_min=None 同样落 1，且不能产出 "var scaleMin = ;"
    out_none = S.set_scale_script(q=4, value=3, scale_max=5, scale_min=None)
    assert "var scaleMin = 1;" in out_none


# ---------------------------------------------------------------------------
#  dropdown.select_dropdown_script — value(int/str) 两条命中路径
# ---------------------------------------------------------------------------
def test_select_dropdown_int_value_generates_targetInt() -> None:
    out = S.select_dropdown_script(q=6, choice_value=2)
    assert "targetInt" in out, "int 类型 choice_value 必须走 targetInt 分支"
    # targetInt 应为 JSON 字符串 "2"（不是 2）
    assert json.dumps("2") in out or '"2"' in out
    assert "return true" in out


def test_select_dropdown_string_value_only_targetStr() -> None:
    out = S.select_dropdown_script(q=6, choice_value="不是数字-xx")
    # targetInt = null
    assert "targetInt = null" in out
    # targetStr 是 json.dumps("不是数字-xx")
    assert json.dumps("不是数字-xx") in out


# ---------------------------------------------------------------------------
#  matrix.fill_matrix_single_script
# ---------------------------------------------------------------------------
def test_fill_matrix_injects_rowmap_via_json_dumps() -> None:
    row_map = {1: 2, 3: 4, 5: "北京"}
    out = S.fill_matrix_single_script(q=9, row_selections=row_map)
    expected_json = json.dumps(row_map, ensure_ascii=False, default=str)
    assert expected_json in out, "row_map 必须以完整 JSON 注入（含 中文键/值 不转义）"
    # 原实现中 name 是 JS 运行时拼接的 "'q' + q + '_' + rowKey"，所以字面出现的是：
    concat_pattern = "'q' + q + '_' + rowKey"
    assert concat_pattern in out, (
        "name='qN_rowIdx' 的动态拼接约定未保留（原先使用 JS 运行时拼接）"
    )


def test_fill_matrix_multi_selects_checkboxes_per_row() -> None:
    """矩阵多选与单选共用一个生成器：两者都得能定位 checkbox，且按"请求值"记账。

    锁的是"共用不漂移"：单选那份若被改回只查 radio，矩阵多选题就会一格都点不上；
    多选也不能"命中一个就收工"。v4.2 P2-9 起逐**请求值**记账（got[w]），每个
    控件只消费一个请求值 —— 多选的多个目标由 boxes 循环继续扫完，效果上等价于
    旧版"只有单选才 break"，且整题成功要求每一行全部到账。
    """
    row_map = {1: [2, 4], 2: ["北京"]}
    out = S.fill_matrix_multi_script(q=9, row_selections=row_map)
    assert json.dumps(row_map, ensure_ascii=False, default=str) in out
    assert 'input[type="checkbox"]' in out, "多选路径没查 checkbox"
    assert "Array.isArray(raw)" in out, "行值是否为数组必须在 JS 侧当场判定"
    assert "got[w] = true;" in out, "每个请求值必须单独记账（v4.2 P2-9）"
    assert "rowsDone === rowsTotal" in out, "整题成功 = 每一行的请求全部到账"
    assert "if (!isMulti) break;" not in out, (
        "逐值记账后旧版的整行 break 已由 got 记账 + continue 取代"
    )
    # 单选那份仍走同一定位约定
    single_out = S.fill_matrix_single_script(q=9, row_selections={1: 2})
    assert 'input[type="checkbox"]' in single_out
    assert "'q' + q + '_' + rowKey" in single_out


# ---------------------------------------------------------------------------
#  submit 模块小片段
# ---------------------------------------------------------------------------
def test_submit_selectors_list_contains_known_ids() -> None:
    out = S.submit_button_fallback_script()
    # 问卷星常见 id 至少包含几个（注意引号形式可能为单或双，都合法）
    assert "#divSubmit" in out, "submit fallback JS 缺少 #divSubmit"
    assert "#ctlNext" in out, "submit fallback JS 缺少 #ctlNext"
    # input[type=submit] 可能被 quote 成 'submit' 或 "submit"，都接受
    assert "type='submit'" in out or 'type="submit"' in out, (
        "submit fallback JS 缺少 input[type=submit]/button[type=submit] 的选择器"
    )


def test_submit_success_detect_contains_keywords() -> None:
    out = S.submit_success_detect_script()
    for kw in ['提交成功', '感谢您的参与', '.submit-succ']:
        assert kw in out, f"success detect JS 缺少关键词 {kw}"


# ---------------------------------------------------------------------------
#  页面级探针：接管 window.alert
# ---------------------------------------------------------------------------
def test_alert_recorder_only_takes_over_alert() -> None:
    """只接管 alert，绝不碰 confirm / prompt。

    后两者的返回值是页面控制流的一部分（"确认提交？"这类模板真用 confirm），
    替用户回答"是"就是替用户提交 —— 一个诊断功能不该有这个权限。
    """
    out = S.install_alert_recorder_script()
    assert "window.alert = function" in out
    assert "window.confirm" not in out
    assert "window.prompt" not in out


def test_alert_recorder_does_not_reload_the_page() -> None:
    """不许在 alert 里顺手刷新页面。

    那是把"页面在报错"变成"页面重来一遍"：故障痕迹被抹干净，
    同类工具 issue 里的"无限自动刷新一道题不做"就是这么来的。
    """
    out = S.install_alert_recorder_script()
    for forbidden in ("location.reload", "window.location", "href ="):
        assert forbidden not in out, f"alert 记录器里出现了导航动作 {forbidden!r}"


def test_alert_recorder_is_idempotent_per_document() -> None:
    """同一 document 重复注入不能把已攒下的文案清掉。"""
    out = S.install_alert_recorder_script()
    assert "if (window.__wjxBlockedAlerts) return true;" in out
    assert "__wjxNativeAlert" in out, "原生 alert 要留着，页面自己可能还要还原它"


def test_read_blocked_alerts_drains_and_bounds() -> None:
    """读一次就清空（下次读到的都是新产生的），并且带上限。"""
    out = S.read_blocked_alerts_script()
    assert "window.__wjxBlockedAlerts = []" in out
    assert "slice(0," in out


# ---------------------------------------------------------------------------
#  生成的 JS 必须是**语法合法**的 JS（结构性回归防线）
#
#  为什么需要这一组：本文件其余断言全是「输出字符串包含某个子串」，
#  子串断言无法发现 JS 语法被破坏——因为 fake driver 从不抛
#  JavascriptException，离线套件结构上看不见坏 JS。set_scale_script 的
#  `var scaleMax = ;` 就是这么溜过去并被锁进断言的。
# ---------------------------------------------------------------------------

def _script_cases() -> dict[str, str]:
    """每个脚本生成器在**边界输入**下的输出。

    边界输入是重点：None / 空列表 / 带引号的文本，正是 Python 侧插值
    最容易产出非法 JS 的地方。
    """
    return {
        "click_option_script__basic": S.click_option_script(q=3, choice=5),
        "click_option_script__zero_ids": S.click_option_script(q=0, choice=0),
        "click_option_script__quote_in_choice": S.click_option_script(
            q=1, choice="a'; alert(1); var x='"
        ),
        "click_question_options_script__basic": S.click_question_options_script(
            q=7, choices=[1, 3, 5]
        ),
        "click_question_options_script__empty_choices": S.click_question_options_script(
            q=7, choices=[]
        ),
        "fill_text_script__quotes": S.fill_text_script(q=2, text='he said "hi"\n\t</script>'),
        "fill_text_script__empty": S.fill_text_script(q=2, text=""),
        "fill_multi_text_script__basic": S.fill_multi_text_script(
            q=14, texts={"q14_0": "张三", "q14_1": 'he said "hi"\n\t</script>'}
        ),
        "fill_multi_text_script__empty": S.fill_multi_text_script(q=14, texts={}),
        "set_scale_script__none_max": S.set_scale_script(q=4, value=3, scale_max=None),
        "set_scale_script__int_max": S.set_scale_script(q=4, value=3, scale_max=5),
        "set_scale_script__min_2": S.set_scale_script(
            q=4, value=10, scale_max=10, scale_min=2
        ),
        "set_scale_script__min_none": S.set_scale_script(
            q=4, value=3, scale_max=5, scale_min=None
        ),
        "select_dropdown_script__int": S.select_dropdown_script(q=6, choice_value=2),
        "select_dropdown_script__str": S.select_dropdown_script(q=6, choice_value='a"b'),
        "fill_matrix_single_script__basic": S.fill_matrix_single_script(
            q=9, row_selections={1: 2, 2: "北京"}
        ),
        "fill_matrix_multi_script__basic": S.fill_matrix_multi_script(
            q=9, row_selections={1: [2, 4], 2: ["北京"]}
        ),
        "fill_sort_script__basic": S.fill_sort_script(q=13, order=["3", "1", "2"]),
        "fill_sort_script__empty": S.fill_sort_script(q=13, order=[]),
        # v3.1 点击式排序：一个是"读当前名次"，一个是"按选项值点某一项"
        "fill_matrix_scale_script__basic": S.fill_matrix_scale_script(
            q=3, row_selections={"q3_0": 4, "q3_1": 2}),
        "fill_matrix_scale_script__empty": S.fill_matrix_scale_script(q=3, row_selections={}),
        "sort_state_script__basic": S.sort_state_script(q=1),
        "click_sort_item_script__basic": S.click_sort_item_script(q=1, value="3"),
        "click_sort_item_script__quote": S.click_sort_item_script(q=1, value='a"b'),
        "option_blank_helper_script__noargs": S.option_blank_helper_script(),
        "fill_option_blank_script__basic": S.fill_option_blank_script(
            q=2, choice=5, text="其他原因"
        ),
        "fill_option_blank_script__quote_in_text": S.fill_option_blank_script(
            q=2, choice="a'\\\"", text='he said "hi"'
        ),
        "fill_option_blank_script__empty_text": S.fill_option_blank_script(
            q=2, choice=5, text=""
        ),
        "submit_button_fallback_script__noargs": S.submit_button_fallback_script(),
        "submit_success_detect_script__noargs": S.submit_success_detect_script(),
        "submit_redirect_veto_script__noargs": S.submit_redirect_veto_script(),
        "manual_submit_watch__noargs": M._ARM_SUBMIT_WATCH_JS,
        "manual_submit_clicked_read__noargs": M._READ_SUBMIT_CLICKED_JS,
        "install_alert_recorder_script__noargs": S.install_alert_recorder_script(),
        "read_blocked_alerts_script__noargs": S.read_blocked_alerts_script(),
        # v4.4 降级定位层（_relocate.py）：共享事件链 + 两腿定位 + 三个 relocated 脚本
        "interaction_chain_helper_script__noargs": S.interaction_chain_helper_script(),
        "relocate_finder_helper_script__noargs": R.relocate_finder_helper_script(),
        "relocate_click_options_script__single": R.relocate_click_options_script(
            q=1, targets=[2], all_choices=[1, 2, 3, 4],
            title="您的性别是？（单选）", is_multi=False,
        ),
        "relocate_click_options_script__multi": R.relocate_click_options_script(
            q=2, targets=[1, 3], all_choices=[1, 2, 3, 4, 5, 6],
            title="常用渠道（多选）", is_multi=True,
        ),
        "relocate_click_options_script__quote_title": R.relocate_click_options_script(
            q=3, targets=[1], all_choices=[1, 2], title='题干带 "引号" 与 \'单引号\'',
            is_multi=False,
        ),
        "relocate_fill_text_script__basic": R.relocate_fill_text_script(
            q=5, text="张三", title="请填写您的姓名",
        ),
        "relocate_fill_text_script__quote": R.relocate_fill_text_script(
            q=5, text="a\"b'c", title=None,
        ),
        "relocate_fill_option_blank_script__basic": R.relocate_fill_option_blank_script(
            q=2, choice=6, all_choices=[1, 2, 3, 4, 5, 6], text="其他原因", title="渠道",
        ),
        "relocate_fill_option_blank_script__quote_in_text": (
            R.relocate_fill_option_blank_script(
                q=2, choice="a'\\\"", all_choices=[1, 2], text='he said "hi"', title=None,
            )
        ),
    }


_SCRIPT_CASES = _script_cases()

# Python 侧把空串/None 插值进 JS 表达式槽位时产生的退化 token 序列。
# 这些片段在合法 JS 里不可能出现，因此无需 node 也能挡住最常见的一类回归。
_DEGENERATE_PATTERNS = (
    "= ;", "=  ;", "= ,", "= )", "= ]", "( ,", ", ,", ", )", "&& )", "|| )",
)


@pytest.mark.parametrize("name", sorted(_SCRIPT_CASES))
def test_script_has_no_empty_interpolation(name: str) -> None:
    """不依赖 node：插值槽位绝不能留空（``var x = ;`` 这一类）。"""
    body = _SCRIPT_CASES[name]
    for pat in _DEGENERATE_PATTERNS:
        assert pat not in body, f"{name} 含退化片段 {pat!r}，疑似 Python 插值留空"


@pytest.mark.skipif(shutil.which("node") is None, reason="本机无 node，跳过 JS 语法解析")
@pytest.mark.parametrize("name", sorted(_SCRIPT_CASES))
def test_script_is_syntactically_valid_js(name: str) -> None:
    """用 ``node --check`` 真正解析生成的 JS（脚本体包进函数作用域）。"""
    body = _SCRIPT_CASES[name]
    # 这些片段是 execute_script 的**函数体**（含 return / arguments），
    # 必须包进 function 才能作为独立程序解析。
    wrapped = "function __probe() {" + body + "\n}\n"
    with tempfile.NamedTemporaryFile(
        "w", suffix=".js", delete=False, encoding="utf-8"
    ) as fh:
        fh.write(wrapped)
        path = fh.name
    try:
        proc = subprocess.run(
            ["node", "--check", path], capture_output=True, text=True, timeout=30
        )
    finally:
        os.unlink(path)
    assert proc.returncode == 0, (
        f"{name} 生成的 JS 语法非法：\n{proc.stderr.strip()[:400]}\n"
        f"--- 前 200 字符 ---\n{body[:200]}"
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="本机无 node，跳过 JS 语法解析")
def test_detect_questions_composed_script_is_syntactically_valid_js() -> None:
    """v4.5：探测脚本拆成注册表段后，整段组合必须仍可被 node 解析。

    detect_questions 从单块内联 JS 改成"前导工具 + 各题型段 + 后处理 + 执行入口"
    的拼接（src/detection.py 的 _compose_detect_script）。拼接错了只有真浏览器
    E2E 能发现 —— 这条把语法错误挡在离线层。各段自身的语义由 E2E 验证，
    这里只管"拼起来是合法 JS"。
    """
    from src.detection import _compose_detect_script

    body = _compose_detect_script()
    # execute_script 的内容是函数体（含 return），必须包进 function 才能独立解析
    wrapped = "function __probe() {" + body + "\n}\n"
    with tempfile.NamedTemporaryFile(
        "w", suffix=".js", delete=False, encoding="utf-8"
    ) as fh:
        fh.write(wrapped)
        path = fh.name
    try:
        proc = subprocess.run(
            ["node", "--check", path], capture_output=True, text=True, timeout=30
        )
    finally:
        os.unlink(path)
    assert proc.returncode == 0, (
        f"detect_questions 组合脚本语法非法：\n{proc.stderr.strip()[:400]}\n"
        f"--- 前 200 字符 ---\n{body[:200]}"
    )


def test_detection_pass_registry_order_is_semantic() -> None:
    """探测注册表的顺序是语义，不是排版：后面的段读前面段写下的 type 决定认领。

    矩阵量表（matrix_scale）只从 scale 手里抢、多空填空（multi_blank）只从
    scale/text 手里抢 —— 顺序重排一次，三类题型的归属就全变，而离线 mock
    对此毫无感知（它们只喂脚本、不执行脚本），只有 E2E 能看见。
    """
    from src.detection import _DETECTION_PASSES

    names = [name for name, _js in _DETECTION_PASSES]
    assert names[0] == "single_multi", "选择题是所有改判的基准，必须最先跑"
    assert names.index("scale") < names.index("matrix_scale")
    assert names.index("scale") < names.index("multi_blank")
    assert names.index("text") < names.index("multi_blank")
    assert names.index("titles") == len(names) - 1, "题干提取必须最后跑"


def test_all_script_builders_are_covered_by_syntax_cases() -> None:
    """防止新增脚本生成器却忘了加进语法防线。

    ``_SCRIPT_CASES`` 的键约定为 ``"<builder 名>__<场景>"``，
    因此「builder 名是某个键的前缀」即视为已覆盖。
    v4.4 起扫描面覆盖 _scripts 与 _relocate 两个模块。
    """
    builders = sorted(
        n for mod in (S, R) for n, o in vars(mod).items()
        if n.endswith("_script") and callable(o) and not n.startswith("_")
    )
    assert builders, "未从 _scripts/_relocate 发现任何 *_script 生成器，导入面可能变了"
    keys = list(_SCRIPT_CASES)
    missing = [b for b in builders if not any(k == b or k.startswith(b + "_") for k in keys)]
    assert not missing, f"以下脚本生成器未纳入 JS 语法测试：{missing}"


def test_no_bare_selector_interpolation_into_js_single_quotes() -> None:
    """v4.5：选择器内插进 JS 只许走 json.dumps，不许裸 ``querySelectorAll('{x}')``。

    page_loader / page_nav / question_stage 曾有四处该形态的内插 —— 选择器含
    单引号时拼出来的是非法 JS，而这类错误 node --check 与离线 mock 都看不见
    （值来自常量，拼接发生在运行时）。这条在源码层堵住整类写法回潮。
    """
    import pathlib as _pathlib
    import re as _re

    src_root = _pathlib.Path(__file__).resolve().parent.parent / "src"
    offenders = [
        str(p.relative_to(src_root.parent))
        for p in src_root.rglob("*.py")
        if "__pycache__" not in str(p)
        and _re.search(r"querySelectorAll\('\{", p.read_text(encoding="utf-8"))
    ]
    assert not offenders, f"仍有裸内插 selector 的 JS 拼接：{offenders}"
