"""分页问卷的翻页阶段（v3.0）。

问卷星的分页把每一页渲染成同一棵 DOM 树里的 ``div.page``，只有当前页可见，
翻页由页尾的"下一页"按钮驱动 —— 它和提交按钮是两个控件，但 **id 会撞**：
``interactions._scripts.SUBMIT_SELECTORS`` 里排着 ``#ctlNext``，那既是某些模板的
"下一页"，也是某些模板的提交键。所以翻页必须在提交之前跑完：先按分页控件语义
找"下一页"，只有确认没有下一页了，才把页面交给 ``find_and_click_submit``。

三种出口：
    ``no_more``  页面上没有可用的下一页 → 已经在最后一页（单页问卷永远走这里）
    ``advanced`` 点完按钮后，可见题号集合变了
    ``failed``   点了按钮但页面没变（JS 卡住 / 平台又弹了验证 / 结构不认识）

翻页失败或分页信号矛盾时，由调用方停止批次并记录原因，不进入提交阶段。
"""

from __future__ import annotations

import json
import time
from typing import Any

from ..config import PAGE_NAV_TIMEOUT
from ..detection import detect_questions
from ..exceptions import raise_non_recoverable
from ..platforms import WJX


class PageProbeError(RuntimeError):
    """分页结构探测不可信；调用方必须停止本份提交，不能按单页放行。"""


# 刻意**不含** ``#ctlNext`` 与 ``.next``：前者在 SUBMIT_SELECTORS 里是提交键，
# 后者会命中无数装饰元素。误点提交键等于"只交了第一页"，比翻不了页糟得多。
NEXT_PAGE_SELECTORS: list[str] = list(WJX.next_page_selectors)

# 分页结构探测：至少要看到 2 个分页容器才承认"这是分页问卷"
_PAGE_WRAPPER_SEL = WJX.page_wrapper_selector
_DETECT_PAGES_JS = f"""
var nodes = document.querySelectorAll({json.dumps(_PAGE_WRAPPER_SEL)});
var ctl = [];
for (var i = 0; i < nodes.length; i++) {{
    var n = nodes[i];
    // 只把"确实装着题目控件"的容器当一页，避免把分页导航条本身数成一页
    if (!n.querySelector || !n.querySelector('input, select, textarea')) continue;
    ctl.push(n);
}}
var pages = ctl.length, shown = 0;
function _hidden(el) {{
    var hidden = el.hidden || (el.style && el.style.display === 'none');
    if (!hidden && window.getComputedStyle
            && window.getComputedStyle(el).display === 'none') hidden = true;
    return hidden;
}}
for (var j = 0; j < ctl.length; j++) {{
    if (!_hidden(ctl[j])) shown += 1;
}}
// v4.2：最后一个**装着控件**的分页容器是否可见 —— 它可见说明已经站在最后一页，
// 这是把"没有下一页按钮"与"最后一页"区分开的唯一判据（CODE_REVIEW_v4.0 P2：
// 此前两者混同，多页问卷中段按钮认不出会被当成最后一页照常提交半份卷）。
var lastVisible = pages > 0 && !_hidden(ctl[pages - 1]);
// 独立的只读检查。即使分页容器没有匹配到，也不能把“下一页”当提交。
var nextSelector = {json.dumps(", ".join(NEXT_PAGE_SELECTORS))};
var controls = document.querySelectorAll(nextSelector + ',button,input[type=button],input[type=submit],a,[role=button],span,div');
var hasNext = Array.prototype.some.call(controls, function(el) {{
    var label = el.getAttribute('aria-label') || '';
    // 父容器的 textContent 包含已隐藏按钮的文字，末页只看渲染出来的内容。
    var text = el.tagName === 'INPUT' ? el.value : el.innerText;
    function isNext(s) {{ return /^(下一页|下页|下一步|next|nextpage)$/i.test((s || '').replace(/\\s+/g, '')); }}
    if (!el.matches(nextSelector) && !isNext(label) && !isNext(text)) return false;
    var style = getComputedStyle(el);
    return style.visibility !== 'hidden' && style.opacity !== '0' && el.getClientRects().length > 0;
}});
return JSON.stringify({{pages: pages, shown: shown, lastVisible: lastVisible, hasNext: hasNext}});
"""


def page_counts(driver: Any) -> tuple[int, int]:
    """``(分页容器数, 其中可见数)``。单页问卷是 ``(0, 0)`` 或 ``(1, 1)``。

    探测失败会抛 :class:`PageProbeError`。这里不能降级成单页：调用方若据此
    继续提交，可能把只答了第一页的问卷交出去。
    """
    pages, shown, _last = _page_geometry(driver)
    return pages, shown


def _page_geometry(driver: Any) -> tuple[int, int, bool]:
    """``(容器数, 可见数, 最后一个容器是否可见)``；探测不可信时抛错。"""
    try:
        raw = driver.execute_script(_DETECT_PAGES_JS)
    except Exception as exc:
        raise_non_recoverable(exc)
        raise PageProbeError(f"分页探测脚本执行失败: {type(exc).__name__}") from exc
    if not isinstance(raw, str):
        raise PageProbeError(f"分页探测返回了非字符串结果: {type(raw).__name__}")
    try:
        data = json.loads(raw)
        pages = data["pages"]
        shown = data["shown"]
        last_visible = data["lastVisible"]
        has_next = data["hasNext"]
    except (ValueError, TypeError, KeyError) as exc:
        raise PageProbeError(f"分页探测结果无法解析: {exc}") from exc
    if type(pages) is not int or type(shown) is not int or not isinstance(has_next, bool):
        raise PageProbeError("分页数量或按钮状态无效")
    if pages < 0 or shown < 0 or shown > pages:
        raise PageProbeError(
            f"分页探测结果自相矛盾: pages={pages}, shown={shown}"
        )
    if not isinstance(last_visible, bool):
        raise PageProbeError(
            f"分页探测的 lastVisible 不是布尔值: {last_visible!r}"
        )
    if has_next and pages < 2:
        raise PageProbeError(f"页面显示「下一页」，只识别到 {pages} 个分页容器，无法确认页序")
    if has_next and last_visible:
        raise PageProbeError("末页仍显示「下一页」，请核对分页结构")
    if (pages and shown != 1) or (pages <= 1 and last_visible != bool(shown)):
        raise PageProbeError(f"分页可见性异常（共 {pages} 个，可见 {shown} 个）")
    return pages, shown, last_visible


def check_page(driver: Any, *, before_submit: bool = False) -> None:
    """页面刚就绪以及提交前都要检查，不能沿用翻页之前的状态。"""
    pages, _, last_visible = _page_geometry(driver)
    if before_submit and pages >= 2 and not last_visible:
        raise PageProbeError("提交前复查发现尚未到达末页")


_CLICK_NEXT_JS_TEMPLATE = """
var sels = %s;
function visible(el) {
    if (!el || el.disabled) return false;
    var st = el.style || {};
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    if (window.getComputedStyle) {
        var cs = window.getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden') return false;
        if (cs.opacity === '0') return false;
    }
    return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
}
for (var i = 0; i < sels.length; i++) {
    var hits = [];
    try { hits = document.querySelectorAll(sels[i]); } catch (_) { continue; }
    for (var j = 0; j < hits.length; j++) {
        if (!visible(hits[j])) continue;
        try { hits[j].scrollIntoView({behavior: 'instant', block: 'center'}); } catch (_) {}
        hits[j].click();
        return 'clicked:' + sels[i];
    }
}
// 兜底：模板千变万化，认文案比再堆选择器稳
var all = document.querySelectorAll('a, button, input[type="button"], input[type="submit"], span, div');
for (var k = 0; k < all.length; k++) {
    var el = all[k];
    // 只点叶子节点：容器 div/span 的 textContent 也会等于"下一页"（文字在它孩子里），
    // 点那种包裹层等于点到一个没有任何翻页语义的 div —— 页面不动，8s 后判失败。
    if (el.children && el.children.length > 0) continue;
    var txt = ((el.value || el.textContent || '') + '').replace(/\\s+/g, '').trim();
    if (txt !== '下一页' && txt !== '下页' && txt !== 'Next') continue;
    if (!visible(el)) continue;
    el.click();
    return 'clicked:text';
}
return 'no_button';
"""


def _visible_question_numbers(driver: Any) -> set[int]:
    """当前可见页的题号集合（``detect_questions`` 已过滤掉隐藏分页的控件）。"""
    return {int(q["q"]) for q in detect_questions(driver) if isinstance(q.get("q"), int)}


def advance_to_next_page(
    driver: Any,
    current_qnums: set[int],
    *,
    timeout: float = PAGE_NAV_TIMEOUT,
    _sleep: Any = time.sleep,
) -> tuple[str, str]:
    """尝试翻到下一页。

    :param current_qnums: 翻页**前**本页的题号集合，用来判断页面是否真的换了
    :return: ``(verdict, detail)`` —— verdict 见模块文档；detail 给人看
    """
    # 先确认"这真是一份分页问卷"：单页问卷没有下一页按钮，但它的提交键可能长得像，
    # 容器和下一页按钮矛盾时，_page_geometry 会拒绝放行。
    try:
        pages, _shown, last_visible = _page_geometry(driver)
    except PageProbeError as exc:
        return "failed", f"分页探测失败（{exc}）→ 不提交"
    if pages < 2:
        return "no_more", f"分页容器 {pages} 个，按单页问卷处理"

    js = _CLICK_NEXT_JS_TEMPLATE % json.dumps(NEXT_PAGE_SELECTORS)
    try:
        raw = driver.execute_script(js)
    except Exception as exc:
        raise_non_recoverable(exc)
        return "failed", f"翻页操作结果不明（{type(exc).__name__}），请核对页面"
    if isinstance(raw, str) and raw.startswith("no_button"):
        # v4.2：no_button 有两种截然不同的含义 ——
        #   a) 最后一个分页容器可见 → 真的站在最后一页 → 照常交提交；
        #   b) 后面还有藏着的分页容器 → 按钮其实存在只是没认出来 → 判失败，
        #      绝不能把只答了前几页的问卷交上去（与"failed 必须整份判失败"
        #      的模块契约同一条红线）。
        if last_visible:
            return "no_more", "未发现可用的下一页按钮（最后的分页容器可见，已在末页）"
        return ("failed",
                f"分页容器共 {pages} 个但最后一个不可见，且未发现下一页按钮 —— "
                "后面的页还没答到，不提交")
    if not isinstance(raw, str) or not raw.startswith("clicked:"):
        # 注入返回了意外形态（被页面脚本改写 / 返回 None）：不猜，交回上层判失败
        return "failed", f"翻页脚本返回意外值（{type(raw).__name__}）"

    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        _sleep(0.3)
        try:
            nums = _visible_question_numbers(driver)
        except Exception as exc:
            raise_non_recoverable(exc)
            return "failed", f"翻页后无法确认题号（{type(exc).__name__}）"
        if nums and nums != current_qnums:
            return "advanced", f"下一页题号 {sorted(nums)}"
    return "failed", f"点击下一页后 {timeout}s 内可见题号没变化"


__all__ = ["NEXT_PAGE_SELECTORS", "PageProbeError", "advance_to_next_page", "page_counts"]
