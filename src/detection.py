"""问卷结构自动探测模块（v2.0 增强版）。

扫描问卷星页面，通过 JS 注入直接操作 DOM，自动提取所有题目的结构信息
（题号、类型、选项值列表 / 文本字段 / 量表级数 / 矩阵行列）。

相比 v1 的改进：
    1. 新增 4 类题型识别：text（填空）、scale（量表）、dropdown（下拉）、matrix_single（矩阵单选）
    2. 所有题型一次性通过单次 execute_script 完成 → 零额外 Selenium 往返
    3. 与 v1 100% 兼容：single/multi 结构完全不变（保持 choices: list[int]），旧调用方无需改动

JS 识别逻辑简述 ::

    ┌────────────────────┬─────────────────────────────────────────────────┐
    │ 题型               │ DOM 特征（问卷星通用结构）                       │
    ├────────────────────┼─────────────────────────────────────────────────┤
    │ single (radio)     │ input[type=radio][name~=qN]                     │
    │ multi (checkbox)   │ input[type=checkbox][name~=qN]                  │
    │ dropdown           │ select[name~=qN] 或 select#selectqN              │
    │ scale              │ div[class~=rate] 或 ul[class~=star] + 子项计数   │
    │ text / textarea    │ input[type=text]#qN 或 textarea#qN              │
    │                    │ （只读框一般跳过，**日期题例外** —— 见下面 field）│
    │ matrix_single      │ table/div 矩阵容器：每行内有一组同 name 的 radio │
    │ sort               │ 两种控件形态，用 sort_mode 区分（作答方式不同）： │
    │                    │  value = ul.lisort + 一个逗号串隐藏域            │
    │                    │  click = ui-listview + 每 li 一个 sortnum/隐藏域 │
    └────────────────────┴─────────────────────────────────────────────────┘
"""

from __future__ import annotations

import json
import time
from typing import Any

from .interactions._scripts import option_blank_helper_script
from .exceptions import TRANSIENT_DOM_EXCEPTIONS, raise_non_recoverable
from .platforms import (
    SurveyPlatform,
    WJX_CONSENT_IDS,
    WJX_CONSENT_KEYWORDS,
    WJX_MOBILE_LAYOUT_SELECTORS,
)


# 两处 execute_script 脚本体共用的 JS 函数声明（见 option_blank_helper_script）：
# 探测时用它认"这一项自带填空框"，作答时用它定位要写入的框，已答扫描时用它判断
# "框填上了没有"。三段判定必须同源，否则会出现"探测说有框、作答找不到框"这种
# 报成功但页面仍是空的分裂。
_OPTION_BLANK_JS: str = option_blank_helper_script()


# ``detect_questions`` 与 ``detect_platform_questions`` **共用**的分页过滤：
# 问卷星把每一页渲染成同一棵 DOM 树里的 div.page，只有当前页可见。
# 不做这层过滤，探测会把后面几页的题也算成"本页题"—— 于是在第 1 页就去点
# 第 3 页的选项，平台只收当前页的输入，结果是"整卷答完"仍被判未答。
# 刻意只认分页容器这一层：量表那些 display:none 的隐藏 radio 不在其列，
# 那是它们的正常形态（v2.6 靠那些 radio 读量表边界）。
#
# 为什么两处必须同源：对拍是拿"本页探测结果"比"本页平台题号"。两边分页口径
# 不一致时，每份分页问卷都会刷一堆"平台有 Q9 我们没探测到"的假警 —— 而假警的
# 代价是用户开始忽略所有提示，真错位也就跟着没人看了。
_PAGE_HIDDEN_JS: str = r"""
function pageHidden(el) {
    var n = el;
    while (n && n !== document.body) {
        var cl = (n.className || '').toString();
        var isPage = /(^|\s)(page|paging|pDiv|question-page|ui-page)(\s|$)/.test(cl)
                  || (n.dataset && n.dataset.page !== undefined);
        if (isPage) {
            if (n.hidden) return true;
            if (n.style && n.style.display === 'none') return true;
            if (window.getComputedStyle
                    && window.getComputedStyle(n).display === 'none') return true;
        }
        n = n.parentElement;
    }
    return false;
}
"""


# 平台自报结构（题号 + 题型码 + 必填标记）的读取脚本。参数依次是候选选择器、
# 题号属性名、题型码属性名、是否只看当前可见页。
# 选择器按候选顺序试到**第一个非空**为止就停：`#fieldset1 > div[topic]` 是问卷星的
# 标准投放，`div[topic][type]` 兜那些换了外层容器的模板。
#
# 两种"看不见"要分清，它们的意思正好相反：
#   * ``skip``  —— 被**跳题 / 互斥**逻辑藏起来的题（不在分页容器里却整块 display:none）。
#     这种题平台本来就不要求答，算进必答题会把一份能交的问卷白拦下来。
#   * 分页隐藏 —— 别的页的题（``pageHidden``）。对拍时不算（两边都只看本页），
#     提交前完整度自检时要算（那时整卷都走完了）。
_PLATFORM_QUESTIONS_JS: str = r"""
var selectors = arguments[0] || [];
var numAttr = arguments[1];
var typeAttr = arguments[2];
var visibleOnly = arguments[3];
var nodes = [];
for (var i = 0; i < selectors.length && nodes.length === 0; i++) {
    var found = document.querySelectorAll(selectors[i]);
    if (found.length) nodes = Array.prototype.slice.call(found);
}
function displayHidden(n) {
    if (n.hidden) return true;
    if (n.style && n.style.display === 'none') return true;
    return !!(window.getComputedStyle && window.getComputedStyle(n).display === 'none');
}
var out = [];
nodes.forEach(function(n) {
    var num = parseInt(n.getAttribute(numAttr), 10);
    var code = n.getAttribute(typeAttr);
    if (isNaN(num) || code === null || String(code).trim() === '') return;
    var paged = pageHidden(n);
    if (displayHidden(n) && !paged) return;          // 跳题藏起来的题：不参与任何判定
    if (visibleOnly && paged) return;                // 对拍：只要本页的题
    var reqAttr = (n.getAttribute('req') || '').trim();
    out.push({
        q: num,
        code: String(code).trim(),
        // 空值、"0"、没有这个属性都算不必答：缺信号一律朝"不拦"的方向降级
        required: reqAttr !== '' && reqAttr !== '0'
    });
});
return JSON.stringify(out);
"""


# ============================================================================
#  detect_questions 的识别段：按题型一张注册表
#
#  这批常量原本是 detect_questions 里 ~500 行的内联 JS（Python 里写的前端）。
#  拆开后每段只认一类题型、可单独阅读；detect_questions 只负责把注册表按序
#  拼进同一次注入（"单次 execute_script，零额外 Selenium 往返"的设计不变）。
#
#  **顺序即语义，注册表不许随意重排**：后面的段读前面段写下的 ``type`` 来
#  决定"认领还是跳过"—— 矩阵量表（5c）只从 scale 手里抢、多空填空（5d）只从
#  scale/text 手里抢、排序（5b）不覆盖非 sort。顺序动一次，三类题型的归属就全变。
# ============================================================================

# ---- 1. 单选 / 多选：radio → single，checkbox → multi ----
_PASS_SINGLE_MULTI: str = r"""
function detectSingleMulti(map, slot) {
// ---------- 1. 单选 / 多选（v1 逻辑，保持完全一致） ----------
    var inputs = document.querySelectorAll(
        'input[type="radio"], input[type="checkbox"]'
    );
    inputs.forEach(function(el) {
        if (pageHidden(el)) return;
        var m = (el.name || '').match(/q(\d+)/);
        if (!m) m = (el.id || '').match(/q(\d+)/);
        if (!m) return;
        var q = parseInt(m[1]);
        var s = slot(q);
        if (!s.choices) s.choices = [];
        s.type = (el.type === 'radio') ? 'single' : 'multi';

        var v = parseInt(el.value);
        if (!isNaN(v) && s.choices.indexOf(v) === -1) {
            s.choices.push(v);
            var label = el.labels && el.labels[0];
            if (!s.choice_labels) s.choice_labels = {};
            s.choice_labels[v] = (label && label.textContent || String(v)).trim();
            // 这一项自带填空框（"其他____"）。勾了它却不写文本，平台会按
            // "该项内容未填写"拦下整题 —— 在本工具侧的样子是提交返回
            // unknown，完全看不出是这一格空着。
            if (optionBlankInput(el)) {
                if (!s.blank_options) s.blank_options = [];
                s.blank_options.push(v);
            }
        }
    });
}
"""

# ---- 2. 下拉：<select> 的 option 文本/数值进 choices ----
_PASS_DROPDOWN: str = r"""
function detectDropdown(map, slot) {
// ---------- 2. 下拉（<select name=qN>） ----------
    var selects = document.querySelectorAll('select');
    selects.forEach(function(sel) {
        if (pageHidden(sel)) return;
        var nm = sel.name || '';
        var id = sel.id || '';
        var m = nm.match(/q(\d+)/) || id.match(/q(\d+)/) || id.match(/selectq(\d+)/);
        if (!m) return;
        var s = slot(m[1]);
        s.type = 'dropdown';

        var choices = [];
        var opts = sel.querySelectorAll('option');
        opts.forEach(function(opt) {
            var val = opt.value;
            if (val === '' || val === null || val === undefined) return;  // 跳过"请选择"空项
            var num = parseInt(val);
            choices.push(isNaN(num) ? val : num);
            if (!s.choice_labels) s.choice_labels = {};
            s.choice_labels[isNaN(num) ? val : num] = (opt.textContent || val).trim();
        });
        if (choices.length > 0) s.choices = choices;
    });
}
"""

# ---- 3. 量表：级数边界优先读隐藏 radio 的真实 value 区间 ----
_PASS_SCALE: str = r"""
function detectScale(map, slot) {
// ---------- 3. 量表 / 评分（问卷星常用 .rate-star / .level / .score-area） ----------
    // 特征：带 rate / star / level / score 的容器，内部子项数 = 分值级数
    var sel = [
        '[class*="rate"]', '[class*="star"]', '[class*="level"]',
        '[class*="score"]', '[class*="rating"]',
        'ul.rate', 'div.rate', 'ul.stars',
    ].join(',');
    var areas = document.querySelectorAll(sel);
    var seen = new Set();
    areas.forEach(function(area) {
        if (pageHidden(area)) return;
        // 找最近的题目容器，取其题号
        var host = area.closest ? area.closest(
            '.field,.div_question,.q-item,li,.question,div[id^="div"]'
        ) : null;
        var qid = null;
        if (host) {
            var idm = (host.id || '').match(/div(\d+)/) || (host.id || '').match(/q(\d+)/);
            if (idm) qid = parseInt(idm[1]);
        }
        // 兜底：area 自身 id / data-q
        if (!qid) {
            var dm = (area.id || '').match(/q(\d+)/) ||
                     (area.dataset && area.dataset.q && parseInt(area.dataset.q));
            if (dm) qid = (typeof dm === 'number') ? dm : parseInt(dm[1]);
        }
        if (!qid || seen.has(qid)) return;
        seen.add(qid);

        // 真卷里评分条还有这一种长相：``ul.modlen5``，每个 li 一个 <a>，
        // 既没有隐藏 radio 也没有数字文本 —— 下面的"数格子"规则数不到它，
        // 于是级数算不出来、这题会被后面的填空分支捡走（2026-09-22 真卷 Q10）。
        // li 的个数就是级数。
        var modLenUl = (area.tagName === 'UL' && /modlen/i.test(area.className || ''))
            ? area : (area.querySelector ? area.querySelector('ul[class*="modlen"]') : null);
        if (modLenUl) {
            var modLis = modLenUl.children;
            var modLinks = 0;
            for (var mi = 0; mi < modLis.length; mi++) {
                if (modLis[mi].tagName === 'LI' && modLis[mi].querySelector('a')) modLinks += 1;
            }
            if (modLinks >= 2 && modLinks <= 12) {
                var ms = slot(qid);
                ms.type = 'scale';
                ms.scale = modLinks;
                ms.scale_min = 1;
                return;
            }
        }

        // ---- 量表边界：优先读隐藏 radio 的真实 value 区间 ----
        // 此前这里写死 s.scale_min = 1 且 s.scale = 选项个数，
        // 于是 2~10 分的量表被识别成 scale=9 / scale_min=1：
        //   作答时永远点不到 10，还会去点根本不存在的 1。
        // radio 的 value 才是权威边界；只有拿不到 radio 时才退回"数格子"。
        var hiddenRadios = document.querySelectorAll(
            'input[type="radio"][name="q' + qid + '"]'
        );
        var scaleVals = [];
        hiddenRadios.forEach(function(r) {
            var v = parseInt(r.value);
            if (!isNaN(v)) scaleVals.push(v);
        });

        var levelMin, levelMax;
        if (scaleVals.length >= 2) {
            levelMin = Math.min.apply(null, scaleVals);
            levelMax = Math.max.apply(null, scaleVals);
        } else {
            // 数内部"可选项"数量（li / a / span 带分数语义）
            var kids = area.querySelectorAll('li, a, span, i');
            var levelCount = 0;
            kids.forEach(function(k) {
                var cls = (k.className || '').toString();
                if (/item|star|level|score|point|right|ok|full/.test(cls) ||
                    /^\d+$/.test((k.textContent || '').trim())) {
                    levelCount++;
                }
            });
            // 常见 5 / 10 级兜底
            if (levelCount < 2 || levelCount > 12) {
                levelCount = hiddenRadios.length;
            }
            levelMin = 1;
            levelMax = levelCount;
        }

        var levels = levelMax - levelMin + 1;
        if (levels >= 2 && levels <= 12) {
            var s = slot(qid);
            s.type = 'scale';
            s.scale = levelMax;
            s.scale_min = levelMin;
        }
    });
}
"""

# ---- 4. 填空：单框文本题（多空在 multi_blank 段） ----
_PASS_TEXT: str = r"""
function detectText(map, slot) {
// ---------- 4. 填空（text / textarea / input[type=text]#qN） ----------
    var fillables = document.querySelectorAll(
        'input[type="text"], input[type="tel"], input[type="number"], input:not([type]), textarea'
    );
    fillables.forEach(function(el) {
        if (el.disabled) return;
        // 只读框里只把**日期题**放过去。真卷（2026-09-22 实测）的日期题长这样：
        //   <input id="q15" name="q15" class="datebox" data-role="datebox"
        //          verify="日期" readonly>
        // 值是 laydate 面板选完后回写进这个框的，所以它天生只读 ——
        // 一并跳过等于整题从探测结果里消失，症状是"必答题没答上"。
        // 其余只读框（量表 / 矩阵的隐藏存储框）仍按老规则挡掉，不能放宽到这里。
        var cls = (el.className || '').toString();
        var verify = (el.getAttribute('verify') || '').trim();
        var isDate = /(^|\s)datebox(\s|$)/.test(cls)
                  || el.getAttribute('data-role') === 'datebox'
                  || /日期|时间/.test(verify);
        if (el.readOnly && !isDate) return;
        if (pageHidden(el)) return;
        // 不可见的文本控件不是给人填的：真卷上量表每级的标注文字装在一个
        // display:none 的 textarea 里，被它勾走就把一道量表题判成填空
        // （2026-09-22 真卷 Q10 的实际错法）。offsetParent 为 null 表示
        // "没有任何可渲染的祖先"，比读 inline style 可靠 —— 隐藏常常来自 CSS 类。
        if (el.offsetParent === null) return;
        var id = el.id || '';
        var name = el.name || '';
        var m = id.match(/^q(\d+)$/) || id.match(/^answerq(\d+)$/) ||
                name.match(/^q(\d+)$/) || id.match(/q(\d+)/);
        if (!m) {
            // 再找父级
            var parent = el.closest ? el.closest('[id*="div"]') : null;
            if (parent) {
                var pm = (parent.id || '').match(/div(\d+)/);
                if (pm) m = pm;
            }
        }
        if (!m) return;
        var qi = parseInt(m[1]);
        // 如果该题已被判为 single/multi（即已有 radio/checkbox 同名），不覆盖
        var existing = map[qi];
        if (existing && existing.type !== undefined && existing.type !== 'text') return;

        var s = slot(qi);
        s.type = 'text';

        // 字段类型先问平台，再猜题干：``verify`` 是问卷星明写在输入框上的
        // 校验语义（真卷上见到 "日期"，同类项目还见过 "城市单选"）。
        // 题干正则留着兜底 —— 大多数填空框根本没有 verify 属性。
        var field = verifyFieldOf(el);
        var txt = (el.placeholder || '') + '|' +
                  (el.getAttribute('aria-label') || '') + '|';
        // 往上找题目文字
        var wrap = el.closest ? el.closest('.field,.div_question,.q-item,li,.question') : null;
        if (wrap) txt += (wrap.textContent || '').substring(0, 80);

        if (field === null) field = guessTextFieldFromText(txt);
        s.field = field;

        if (field === 'date') {
            // laydate 的渲染参数就挂在这个框上（wjxdate.js 读的就是这两个属性）：
            // ``datelimit`` 是 "min|max"，``datelimittype`` 1=月 / 3=日期时间 / 4=时间，
            // 其余按日期。生成**范围外**的值会被平台自己的校验清掉，等于白答，
            // 所以把边界一起带回去，让 answering_v2 照着格式与区间生成。
            var kind = 'date';
            var dlt = (el.getAttribute('datelimittype') || '').trim();
            if (dlt === '1') kind = 'month';
            else if (dlt === '3') kind = 'datetime';
            else if (dlt === '4') kind = 'time';
            s.date_kind = kind;
            var lim = (el.getAttribute('datelimit') || '').split('|');
            if (lim[0] && lim[0].trim()) s.date_min = lim[0].trim();
            if (lim[1] && lim[1].trim()) s.date_max = lim[1].trim();
        }
    });
}
"""

# ---- 5. 矩阵单选/多选：行控件 name 形如 qN_R ----
_PASS_MATRIX: str = r"""
function detectMatrix(map, slot) {
// ---------- 5. 矩阵（每行一组控件，同题不同行 name 是 qN_1 / qN_2 ...） ----------
    // radio → matrix_single，checkbox → matrix_multi。v3.0 之前这里只看 radio，
    // 于是矩阵多选题被整题识别成"没有题目"或降级成单选，答出来的形状还不对。
    var allBoxes = document.querySelectorAll(
        'input[type="radio"], input[type="checkbox"]'
    );
    var matrixMap = {};  // qN -> { rows: Set(R), cols: Set(values), kind: 'radio'|'checkbox' }
    allBoxes.forEach(function(r) {
        if (pageHidden(r)) return;
        var m = (r.name || '').match(/^q(\d+)_(\d+)$/);
        if (!m) return;
        var qN = parseInt(m[1]);
        var rowN = parseInt(m[2]);
        if (!matrixMap[qN]) {
            matrixMap[qN] = { rows: new Set(), cols: new Set(), kinds: new Set() };
        }
        matrixMap[qN].rows.add(rowN);
        matrixMap[qN].kinds.add(r.type);
        var v = parseInt(r.value);
        if (!isNaN(v)) matrixMap[qN].cols.add(v);
    });

    Object.keys(matrixMap).forEach(function(qN) {
        var qi = parseInt(qN);
        var s = slot(qi);
        var entry = matrixMap[qN];
        // 如果该题已被识别为 single/multi，且 matrix 的 row 只有 1 条 → 保留 single
        if (s.type === 'single' || s.type === 'multi') {
            if (entry.rows.size <= 1) return;
        }
        var rowsArr = Array.from(entry.rows).sort(function(a, b) { return a - b; });
        var colsArr = Array.from(entry.cols).sort(function(a, b) { return a - b; });
        if (rowsArr.length < 2 || colsArr.length < 2) return;
        // 混合类型（既有 radio 又有 checkbox）按 radio 处理：行内单选是更强的约束
        var isMulti = entry.kinds.has('checkbox') && !entry.kinds.has('radio');
        s.type = isMulti ? 'matrix_multi' : 'matrix_single';
        s.rows = rowsArr;
        s.cols = colsArr;
    });
}
"""

# ---- 5c. 矩阵量表：table.matrix-rating + a[dval] ----
_PASS_MATRIX_SCALE: str = r"""
function detectMatrixScale(map, slot) {
// ---------- 5c. 矩阵量表（真卷 type=6 的另一形态：格子里不是 radio 而是一排 <a>） ----------
// 结构（2026-09-22 真卷实测）：``table.matrix-rating`` 里每个数据行是
// ``<tr tp="d" fid="q7_0" id="drv7_1">``，行内一格一个 ``<a dval="1..5">``，
// 而**提交槽名就写在行的 fid 上** —— 平台自己标的，不用像同类项目那样按
// "容器子元素数 - 3" 去猜行数。
// 为什么必须显式认下来：这种 table 的 class 含 "rating"，会被上面的量表分支
// 先抢走 —— "两行各 5 级"于是被判成一个 4 级量表，作答点到根本不存在的控件上，
// 症状要延后到提交那一步才暴露。
    var tables = document.querySelectorAll('table[class*="matrix-rating"], table[class*="matrixtable"]');
    tables.forEach(function(tb) {
        if (pageHidden(tb)) return;
        var dataRows = tb.querySelectorAll('tr[tp="d"][fid]');
        if (dataRows.length < 1) return;
        var host = tb.closest ? tb.closest('[topic], .field, .div_question, div[id^="div"]') : null;
        var idm = (host && host.id) ? host.id.match(/div(\d+)/) : null;
        if (!idm) return;
        var qi = parseInt(idm[1]);
        var existing = map[qi];
        // 只从量表手里抢（那是本分支要修的错判）；别的题型已经认领就不动
        if (existing && existing.type && existing.type !== 'scale') return;

        var slots = [], cols = null, bad = false;
        for (var r = 0; r < dataRows.length; r++) {
            var fid = dataRows[r].getAttribute('fid');
            var dv = Array.prototype.map.call(
                dataRows[r].querySelectorAll('a[dval]'),
                function (a) {
                    var raw = a.getAttribute('dval');
                    var n = parseInt(raw, 10);
                    return String(raw) === String(n) ? n : raw;
                });
            if (!fid || dv.length < 2) { bad = true; return; }   // 宁缺毋滥：整表不认
            slots.push(String(fid));
            if (cols === null) cols = dv;
            else if (dv.length !== cols.length) cols = null;      // 行间列数不齐，不是规整量表
        }
        if (bad || cols === null) return;

        var s = slot(qi);
        s.type = 'matrix_scale';
        s.rows = slots;         // 提交槽名（fid），不是行号
        s.cols = cols;
        // 量表分支留下的痕迹必须清掉：留着会让结构签名与作答都读错
        delete s.scale;
        delete s.scale_min;
        delete s.choices;
        delete s.blank_options;
    });
}
"""

# ---- 5d. 多空填空：同题 ≥2 个可见 textarea（平台 type=9） ----
_PASS_MULTI_BLANK: str = r"""
function detectMultiBlank(map, slot) {
// ---------- 5d. 多空填空（平台 type=9：一题多个可见 textarea，逐框写文本） ----------
// 结构（2026-09-22 真卷 Q14 实测）：两个**可见**的 textarea#q14_0 / #q14_1
// （一空一框，readOnly=false），外层 table.matrix-rating 的 class 含 "rating"
// —— 会被第 3 步的量表分支先抢走；而它既没有 tr[tp="d"][fid] 也没有 a[dval]，
// 矩阵量表分支（5c）接不住它。于是它顶着 scale 的判定被按量表作答，
// 答案写错地方 —— 这是"探测自己判错题型"锚定看不穿的又一例（签名跟着探测走）。
//
// 认领条件刻意收窄：**同题 ≥2 个**可见、可写、id/name 形如 qN_M 的 textarea，
// 且只从 scale / text 手里抢（那是两类已知错判）。矩阵量表的提交槽
// （input#qN_M）不是 textarea，不会误伤；"其他____"的选项框（qN_M_text）
// 被 $ 锚定与 isOptionLevelBlank 挡掉；只剩一框的不抢 —— 单框走第 4 步的
// 填空路径，fill_text 的宽松 id 兜底本来就够得着它。
    var boxes = {};   // qN -> [{token, el}]
    document.querySelectorAll('textarea').forEach(function(el) {
        if (el.disabled || el.readOnly) return;
        if (pageHidden(el)) return;
        if (el.offsetParent === null) return;
        if (isOptionLevelBlank(el)) return;
        var m = (el.id || '').match(/^q(\d+)_(\d+)$/)
             || (el.name || '').match(/^q(\d+)_(\d+)$/);
        if (!m) return;
        var qn = parseInt(m[1]);
        if (!boxes[qn]) boxes[qn] = [];
        boxes[qn].push({ token: el.id || el.name, el: el });
    });
    Object.keys(boxes).forEach(function(qN) {
        if (boxes[qN].length < 2) return;
        var qi = parseInt(qN);
        var existing = map[qi];
        if (existing && existing.type && existing.type !== 'scale'
                && existing.type !== 'text') return;

        var s = slot(qi);
        s.type = 'text';
        // 每格的字段类型单独判：先问这一格自己的 verify，再猜它所在**行**的
        // 标签文字，最后才退到题干 —— 行标签必须与题干分开猜，否则"姓名"行
        // 会吃到同一题另一格"手机号"的关键词（猜的顺序里姓名在前）。
        s.blanks = boxes[qN].map(function(b) {
            var field = verifyFieldOf(b.el);
            if (field === null) {
                var rowTxt = '';
                var row = b.el.closest ? b.el.closest('tr') : null;
                if (row) {
                    var cells = row.querySelectorAll('td, th');
                    for (var ci = 0; ci < cells.length; ci++) {
                        if (cells[ci].contains(b.el)) continue;
                        rowTxt += (cells[ci].textContent || '') + '|';
                    }
                }
                if (rowTxt) field = guessTextFieldFromText(rowTxt);
            }
            if (field === null) {
                var wrap = b.el.closest ? b.el.closest('.field,.div_question,.q-item,.question') : null;
                if (wrap) field = guessTextFieldFromText(wrap.textContent || '');
            }
            return { id: String(b.token), field: field };
        });
        // 量表分支的残留必须清掉（签名与作答都读它们）；顶层 field 是
        // "单框"时代的语义，多框时以每格的为准，留着会误导配置与显示。
        delete s.scale;
        delete s.scale_min;
        delete s.field;
    });
}
"""

# ---- 5b. 排序题：value / click 两种控件形态 ----
_PASS_SORT: str = r"""
function detectSort(map, slot) {
// ---------- 5b. 排序题（两种控件形态，作答方式不同，见 src/interactions/sort.py） ----------
// ① 逗号串形态（v3.0 认的那种）：ul 的 class 含 "sort"（老页面是 ul.lisort），
//    提交值装在同域那**一个** ``input[name=qN]`` 里，形如 "3,1,2"。
// ② 点击形态（2026-09-22 真卷实测）：``ul.ui-controlgroup.ui-listview``，
//    每个 li 带一个 ``span.sortnum``（平台自己写名次的地方）和一个
//    ``input[type=hidden][name=qN][value=序号]``。这些隐藏域的 value **恒为 1,2,3 不变**，
//    排名只活在 **li 的 DOM 顺序**里；提交时同名 input 按 DOM 顺序一起交出去 ——
//    实测按 3→1→2 点完之后 ``FormData.get('q12')`` 就是 "3,1,2"。
//    所以这种形态**只能按目标顺序点击**：往第一个 input 里写 "3,1,2"，
//    等于把选项 1 的身份换成了一串数字，交上去是脏数据。
// 认不出题号就不认这题 —— 认错了比认不到更糟（会去重排别人的列表）。
    var lists = document.querySelectorAll('ul, ol');
    lists.forEach(function(ul) {
        if (pageHidden(ul)) return;
        var lis = [];
        for (var i = 0; i < ul.children.length; i++) {
            if (ul.children[i].tagName === 'LI') lis.push(ul.children[i]);
        }
        if (lis.length < 2) return;

        // 点击形态的判据：每个 li 都有 sortnum + 一个 name=qN 的隐藏域。
        // 要求"每个"而不是"有"，是为了不把别的带序号的列表认成排序题。
        var clickQ = null, clickItems = [];
        var allClick = lis.every(function(li) {
            var num = li.querySelector('span.sortnum');
            var hid = li.querySelector('input[type="hidden"]');
            var m = hid ? (hid.name || hid.id || '').match(/^q(\d+)(?:_\d+)?$/) : null;
            if (!num || !hid || !m) return false;
            if (clickQ === null) clickQ = parseInt(m[1]);
            else if (clickQ !== parseInt(m[1])) return false;
            clickItems.push(hid.value !== '' ? String(hid.value) : String(clickItems.length + 1));
            return true;
        });

        var cls = (ul.className || '').toString();
        var s = null, q = null;

        if (clickQ !== null && allClick) {
            q = clickQ;
            s = slot(q);
            if (s.type && s.type !== 'sort') return;
            s.type = 'sort';
            s.items = clickItems;
            s.sort_mode = 'click';
            return;
        }
        if (!/sort/i.test(cls)) return;

        var items = lis.map(function(li, idx) {
            var v = li.getAttribute('value')
                 || li.getAttribute('data-value')
                 || li.getAttribute('data-id');
            return v !== null && v !== '' ? v : String(idx + 1);
        });

        // ① 容器自身 id：问卷星常用 q13_list / sortq13 这类带题号前缀的 id
        var um = (ul.id || '').match(/^q(\d+)(?:$|[^0-9])/);
        if (um) q = parseInt(um[1]);
        // ② 同域的隐藏 input（提交值就装在这里）—— 刻意不用 closest('[id]')，
        //    那会先匹配到 ul 自己，把 scope 缩成一个查不到任何东西的节点
        var scope = (ul.closest && ul.closest('.field, .div_question, .question'))
                 || ul.parentNode;
        var hidden = scope ? scope.querySelectorAll('input[type="hidden"]') : [];
        for (var h = 0; h < hidden.length && q === null; h++) {
            var hm = (hidden[h].name || hidden[h].id || '').match(/^q(\d+)$/);
            if (hm) q = parseInt(hm[1]);
        }
        // ③ 题目容器 id（div13 / divquestion13）
        if (q === null && scope && scope.id) {
            var cm = scope.id.match(/(?:div|q)(\d+)$/);
            if (cm) q = parseInt(cm[1]);
        }
        if (q === null) return;

        s = slot(q);
        if (s.type && s.type !== 'sort') return;   // 已被别的题型占用 → 不覆盖
        s.type = 'sort';
        s.items = items;
        s.sort_mode = 'value';
    });
}
"""

# ---- 6. 题干文本：权重锚定用 ----
_PASS_TITLES: str = r"""
function detectTitles(map, slot) {
// ---------- 6. 题干文本（v3.0 权重锚定用） ----------
// 只取题面元素自己的文字，绝不退回到"整个容器 textContent" ——
// 那样会把选项文案一起吸进来，作者改一个选项就换一道题，锚点比题号更脆。
    var TITLE_SEL = '.topichtml, h2.t, .field-label, .quetitle,'
                  + ' .question-title, .field-label-text, .qtitle,'
                  + ' [class*="topichtml"]';
    Object.keys(map).forEach(function(q) {
        var s = map[q];
        var host = document.getElementById('divquestion' + q)
                || document.getElementById('div_question_' + q);
        if (!host) {
            // 矩阵题的控件 name 是 qN_R（N 题号、R 行号），只查 [name="qN"] 会漏整道题
            host = document.querySelector(
                '[id="q' + q + '"], [name="q' + q + '"],'
                + ' [id^="q' + q + '_"], [name^="q' + q + '_"]'
            );
        }
        if (!host) return;
        // Hidden question containers are different from hidden page wrappers.
        var box = host.closest('[topic], [data-topic], .div_question, .field[type]') || host.parentElement;
        for (var parent = box; parent && parent !== document.body; parent = parent.parentElement) {
            var page = parent.matches('.page,.paging,.pDiv,.question-page,.ui-page,[data-page]');
            var condition = parent.hasAttribute('data-conditional') ||
                (parent.getAttribute('relation') || '').trim() ||
                (parent.getAttribute('data-relation') || '').trim();
            var hidden = !page && (parent.hidden || parent.getAttribute('aria-hidden') === 'true' ||
                getComputedStyle(parent).display === 'none');
            if (condition || hidden) {
                s.conditional = true;
                s.branch_reason = hidden ? '题目或分组当前隐藏' : '存在条件分支';
                break;
            }
        }
        if (s.title) return;
        // 从命中的控件**往上爬**，逐层找题面：closest('.field') 只会停在
        // 控件包装层，而题面是它的兄弟节点（真页面与 mock 都是这个结构）。
        var text = '';
        for (var node = host; node && node !== document.body; node = node.parentElement) {
            if (!node.querySelector) break;
            var t = node.querySelector(TITLE_SEL);
            if (t) { text = t.textContent || ''; break; }
        }
        text = text.replace(/\s+/g, ' ').trim();
        if (!text) return;
        s.title = text.substring(0, 120);
    });
}
"""

# ---- 第 4 段与 5d 段共用的字段判定路：先问平台 verify 属性，再用文本线索兜底 ----
# 两条路必须同源；多空填空的每格各判一次，行标签与题干分开猜。
_FIELD_GUESS_JS: str = r"""
// ---------- 工具：字段类型的两条判定路（第 4 步与 5d 共用，必须同源） ----------
// 先问平台的 verify 属性（问卷星明写在输入框上的校验语义），再用文本线索猜。
// 两条路拆成两个函数：多空填空的每一格都要各判一次，而"行标签"与"题干"
// 必须分开猜 —— 行标签混进题干一起 match，"姓名"行会吃到同一题另一格
// "手机号"的关键词（猜的顺序里姓名在前）。
function verifyFieldOf(el) {
    var verify = (el.getAttribute('verify') || '').trim();
    var cls = (el.className || '').toString();
    var isDate = /(^|\s)datebox(\s|$)/.test(cls)
              || el.getAttribute('data-role') === 'datebox'
              || /日期|时间/.test(verify);
    var field = null;
    if (isDate || /日期|时间/.test(verify)) field = 'date';
    else if (/邮箱/.test(verify)) field = 'email';
    else if (/手机|电话/.test(verify)) field = 'phone';
    else if (/身份证|证件/.test(verify)) field = 'idcard';
    else if (/数字|数值/.test(verify)) field = 'age';   // 纯数字框：按年龄档生成最安全
    if (field === null) {
        // 地区题的三条平台侧信号（同类项目在 HTML 里就是靠这三条认的）：
        // 控件类名 get_Local、onclick 打开城市选择器 opencitybox、
        // verify 写着省市/地区语义。判成 region 才能只交"省 市"，
        // 判成 address 会把整条街道门牌塞进级联框。
        var onclick = el.getAttribute('onclick') || '';
        var isRegion = (el.classList && el.classList.contains('get_Local'))
            || /opencitybox/i.test(onclick)
            || /地图|省市|省份|城市|地区|区县/.test(verify);
        if (isRegion) field = 'region';
    }
    return field;
}
function guessTextFieldFromText(txt) {
    txt = String(txt || '').toLowerCase();
    // 身份证放在最前：题干必然含"身份证/证件号"， specificity 最高；
    // 漏了它 answer 侧会落到自由短句兜底 —— 18 位证件号的位置出现
    // 一句"整体体验非常不错"，这份数据必废（v4.2 前正是这个形状）。
    if (/身份证|证件号|证件号码/.test(txt)) return 'idcard';
    if (/姓名|名字|name|您的称呼|称呼/.test(txt)) return 'name';
    if (/手机|电话|mobile|phone|tel|联系方式/.test(txt)) return 'phone';
    if (/邮箱|e-mail|email|mail/.test(txt)) return 'email';
    if (/地址|住址|addr|address/.test(txt)) return 'address';
    if (/所在地区|所在区域|省市|户籍地|现居住地区/.test(txt)) return 'region';
    if (/年龄|岁数|age/.test(txt)) return 'age';
    if (/公司|单位|学校|工作|org|company/.test(txt)) return 'company';
    return null;
}
"""

# ---- 后处理：排序 choices、清理改判后的顶层脏字段、按题号升序输出 ----
_POSTPROCESS_JS: str = r"""
function postprocessQuestions(map) {
    var result = [];
// ---------- 后处理：single/multi 的 choices 排序；清理 scale/text/matrix 的顶层脏字段；按题号升序输出 ----------
Object.keys(map).forEach(function(q) {
    var it = map[q];
    if (it.type === 'scale' || it.type === 'text'
            || it.type === 'matrix_single' || it.type === 'matrix_multi'
            || it.type === 'matrix_scale') {
        delete it.choices;
        // 矩阵/量表的控件 name 也带 qN，第 1 步会把它们先记成选择题；
        // 题型改判后这些"哪一项要填空"的结论不再适用于本体的定位方式。
        delete it.blank_options;
    }
    if (!it.choices) delete it.choice_labels;
    if (it.choices && typeof it.choices.sort === 'function') {
        it.choices.sort(function(a, b) {
            if (typeof a === 'number' && typeof b === 'number') return a - b;
            return String(a).localeCompare(String(b));
        });
        if (it.choice_labels) {
            it.choice_labels = it.choices.map(function(v){ return it.choice_labels[v] || String(v); });
        }
    }
});
Object.keys(map)
    .map(function(k) { return parseInt(k); })
    .sort(function(a, b) { return a - b; })
    .forEach(function(q) {
        result.push(map[q]);
    });

return JSON.stringify(result);
}
"""

# ---- 执行入口：map 与 slot 只在这里定义，各段以参数接收 ----
# 段与段之间只通过 map 传话 —— 这正是"顺序即语义"的载体。
_DETECT_RUNNER_JS: str = r"""
return (function() {
    var map = {};   // qnum(int) -> question dict

    function slot(q) {
        var qi = parseInt(q);
        if (!map[qi]) map[qi] = { q: qi };
        return map[qi];
    }

    var passes = [detectSingleMulti, detectDropdown, detectScale, detectText,
                  detectMatrix, detectMatrixScale, detectMultiBlank, detectSort,
                  detectTitles];
    for (var i = 0; i < passes.length; i++) { passes[i](map, slot); }
    return postprocessQuestions(map);
})();
"""

# 注册表：detect_questions 与 JS 语法防线（tests/test_js_scripts.py）都从这里取段。
# 元组序 = 注入执行序，见上方"顺序即语义"的说明。
_DETECTION_PASSES: tuple[tuple[str, str], ...] = (
    ("single_multi", _PASS_SINGLE_MULTI),
    ("dropdown", _PASS_DROPDOWN),
    ("scale", _PASS_SCALE),
    ("text", _PASS_TEXT),
    ("matrix", _PASS_MATRIX),
    ("matrix_scale", _PASS_MATRIX_SCALE),
    ("multi_blank", _PASS_MULTI_BLANK),
    ("sort", _PASS_SORT),
    ("titles", _PASS_TITLES),
)


def _compose_detect_script(*, all_pages: bool = False) -> str:
    """拼出 detect_questions 的整段注入脚本（前导工具 + 各识别段 + 后处理 + 执行入口）。"""
    return (
        _OPTION_BLANK_JS
        + ("function pageHidden(el) { return false; }\n" if all_pages else _PAGE_HIDDEN_JS)
        + _FIELD_GUESS_JS
        + "".join(js for _name, js in _DETECTION_PASSES)
        + _POSTPROCESS_JS
        + _DETECT_RUNNER_JS
    )


def detect_questions(driver: Any) -> list[dict]:
    """扫描当前页面，自动提取所有题目的结构信息（v2.0 全题型版）。

    实现方式：
      单次 execute_script 注入 → 串行识别 6 类题型 → 按题号合并去重
      → 升序排序后返回。相比 Selenium 原生查找元素速度快一个数量级，
      且不会被问卷星的动态渲染干扰。

    参数：
      driver : Selenium WebDriver 实例

    返回：
      list[dict]，每个元素至少包含 ``q`` 和 ``type``；识别到题面元素时附带
      ``title``（题干文本，去掉多余空白、最长 120 字，v3.0 权重锚定用）。
      各题型的额外字段如下：

      **V1 兼容（单选 / 多选）** ::

          {"q": 1, "type": "single", "choices": [1, 2, 3, 4]}
          {"q": 2, "type": "multi",  "choices": [1, 2, 3]}

      单选/多选的某一项自带填空框（"其他____"）时多一个键，值是**那些选项的
      option value**（与 ``choices`` 同域，不是下标）::

          {"q": 2, "type": "multi", "choices": [1, 2, 3], "blank_options": [3]}

      **V2 新增题型** ::

          # 下拉（等价单选，choices 是选项文本或数值）
          {"q": 3, "type": "dropdown", "choices": ["A", "B", "C", "D"]}

          # 量表打分：scale=N 表示 1..N 分
          {"q": 4, "type": "scale", "scale": 5}

          # 填空题：field 表示字段类型（name/phone/email/address/region/age/
          # company/date/None），供 answering_v2 与 src/persona 匹配。
          # field="date" 的是**日期题**：平台把它做成只读框（值由 laydate 面板回填），
          # 所以它是这批里唯一允许 readOnly 通过的一条；date_kind / date_min /
          # date_max 来自框上的 datelimittype / datelimit，生成范围外的值会被平台
          # 自己的校验清掉。
          # field="region" 是**地区题**（get_Local / opencitybox / verify 含省市），
          # 只交"省 市"两段；真做成城市选择器那种只读框目前仍按不可填跳过，
          # 症状会由提交前完整度自检报出来（这类逐题 DOM 交互为什么没有全离线
          # 防线，记在 docs/coverage.md「仍然没有防线的地方」那一节）。
          {"q": 5, "type": "text",  "field": "name"}
          {"q": 15, "type": "text", "field": "date", "date_kind": "date"}
          {"q": 16, "type": "text", "field": "region"}

          # 多空填空（平台 type=9）：一题多个可见框，一空一框（真卷 2026-09-22
          # Q14 的形态）。顶层不再有 field，每格的字段类型与提交槽名记在 blanks
          # 里，作答逐框写文本；结构签名是 text:Nblanks（N = 格数），与单框填空
          # 的 "text" 区分开。
          {"q": 14, "type": "text",
           "blanks": [{"id": "q14_0", "field": "name"},
                      {"id": "q14_1", "field": "phone"}]}

          # 排序题：items 是选项值（DOM 顺序），sort_mode 区分两种控件形态 ——
          # "value" 是老页面那种一个隐藏域装逗号串，"click" 是真卷那种
          # **排名只写在 li 的 DOM 顺序里**、只能按序点击的形态。作答走
          # interactions/sort.py 的另一条腿，写逗号串会污染选项身份。
          {"q": 13, "type": "sort", "items": ["1", "2", "3"], "sort_mode": "click"}

          # 矩阵单选：rows 为行标签数组 / 索引，cols 为列标签数组 / 索引
          {"q": 6, "type": "matrix_single",
           "rows": [1, 2, 3], "cols": [1, 2, 3, 4, 5]}
    """
    raw = driver.execute_script(_compose_detect_script())
    return json.loads(raw)


def inspect_static_questions(driver: Any) -> list[dict]:
    """Read the currently loaded structure, without navigating or editing the form."""
    return json.loads(driver.execute_script(_compose_detect_script(all_pages=True)))


def inspect_loaded_questions(driver: Any, *, samples: int = 4, interval: float = 0.12) -> list[dict]:
    """Observe a short DOM settling window. Do not navigate or select branch answers."""
    seen: dict[int, dict] = {}
    changed: set[int] = set()
    prior: dict[int, dict] | None = None
    current: dict[int, dict] = {}
    for index in range(max(2, samples)):
        if index:
            time.sleep(interval)
        items = inspect_static_questions(driver)
        current = {int(q["q"]): q for q in items}
        if len(current) != len(items):
            raise ValueError("题号重复，无法确认页面结构")
        if prior is not None:
            changed.update(set(prior) - set(current))
            changed.update(i for i in current.keys() & prior.keys() if current[i] != prior[i])
        seen.update(current)
        prior = current
    for i in changed:
        seen[i] = dict(seen[i], conditional=True, branch_pending=True,
                       branch_reason="探测时题目消失或结构变化")
    return [seen[i] for i in sorted(seen)]


def detect_platform_questions(
    driver: Any,
    platform: SurveyPlatform,
    *,
    visible_only: bool = True,
) -> list[dict]:
    """读平台自己标在题目容器上的结构：``[{"q": 7, "code": "6", "required": True}, ...]``。

    与 :func:`detect_questions` 的区别在于**信息来源**：那边是我们从控件形状反推
    出来的结构，这边是平台明写的结构。两者对不上就说明其中一边错了，而"我们探测
    出来的题型"是没法自己发现自己是错的 —— ``question_signature`` 算签名时用的
    就是这个探测结果，探测判错时签名跟着错，锚点比对也就一路放行。

    这是**只读旁路**，不参与作答，也不改变任何作答行为：拿不到信号（模板不带这些
    属性、候选选择器全部落空、脚本被页面改写）就返回空列表，调用方据此**静默跳过
    对拍**。平台没自报结构不等于我们探测错了，把它报成警报只会训练用户忽略提示。

    分页问卷只返回**当前可见页**的题 —— 与 ``detect_questions`` 共用
    ``_PAGE_HIDDEN_JS``，两边口径必须一致，理由见那段的注释。
    ``visible_only=False`` 时返回**整卷**的题（含其它页上那些），给提交前的完整度自检用；
    两种情况下被跳题 / 互斥逻辑藏起来的题都不返回 —— 那种题平台本来就不要求答。

    每项的 ``required`` 取自容器上的 ``req`` 属性（真卷实测 ``req="1"``）。
    **没有这个属性、或值是 ``0``，一律算不必答**：这条判据只在"确定会被平台拦下"时
    才拦停，宁可少拦也不能拦错 —— 拦错一次就是一单本来能交的问卷被判失败。
    """
    if not platform.question_marker_selectors:
        return []
    raw = driver.execute_script(
        _PAGE_HIDDEN_JS + _PLATFORM_QUESTIONS_JS,
        list(platform.question_marker_selectors),
        platform.question_number_attr,
        platform.question_type_attr,
        bool(visible_only),
    )
    if not isinstance(raw, str):
        return []
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(items, list):
        return []

    out: list[dict] = []
    seen: set[int] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            qi = int(item.get("q"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        code = str(item.get("code") or "").strip()
        # 同一题号出现两次（嵌套容器 / 模板异常）时保留第一个：对拍只要有个读数，
        # 拿两个互相矛盾的读数去比我们的探测，等于自己造警。
        if not code or qi in seen:
            continue
        seen.add(qi)
        out.append({"q": qi, "code": code,
                    "required": bool(item.get("required"))})
    return sorted(out, key=lambda d: int(d["q"]))


def detect_answered_questions(driver: Any) -> set[int]:
    """扫描当前页面，返回「已经填好的题号集合」（用于断点续填）。

    单次 JS 注入，覆盖 V2 全部 6 类题型的"已答"判定规则：

    ================================ ===========================================
    题型                              判定"已填"的 DOM 条件
    ================================ ===========================================
    single / radio                  ``input[name=qN]:checked`` 存在
    multi / checkbox                ``input[name=qN]:checked`` 数量 > 0
    dropdown                        ``select[name=qN].selectedIndex > 0``
                                     （0 = "请选择"占位项，视为未填）
    scale / rating                  同 single（隐藏 radio 命中 :checked）
                                     兜底：容器内有 ``.jqchecked/.checked/.on`` 子项
    text / textarea                  ``#qN.value`` 或 ``textarea[name=qN].value``
                                     非空字符串；contentEditable 走 ``innerText``
    matrix_single                    每行 ``input[name=qN_R]:checked`` 都存在
                                     （任一行未选 → 整题视为未填，跳过不填）
    ================================ ===========================================

    :param driver: Selenium WebDriver
    :return:       set[int]，元素是已答的题号；探测失败/页面无题 → 空集合
    """
    raw = driver.execute_script(_OPTION_BLANK_JS + r"""
return (function() {
    var answered = {};
    var blankPending = {};   // 勾了"其他____"但那一格还没写字的题号

    // ---------- 1. 单选 / 多选 ----------
    document.querySelectorAll('input[type="radio"], input[type="checkbox"]').forEach(function(el) {
        var m = (el.name || '').match(/q(\d+)/) || (el.id || '').match(/q(\d+)/);
        if (!m) return;
        var q = parseInt(m[1]);
        if (el.checked) {
            var blank = optionBlankInput(el);
            if (blank && !(blank.value || '').trim()) {
                blankPending[q] = true;
            } else {
                answered[q] = true;
            }
        }
    });

    // ---------- 2. 下拉 ----------
    document.querySelectorAll('select').forEach(function(sel) {
        var nm = sel.name || '', id = sel.id || '';
        var m = nm.match(/q(\d+)/) || id.match(/q(\d+)/) || id.match(/selectq(\d+)/);
        if (!m) return;
        var q = parseInt(m[1]);
        // selectedIndex === 0 通常是"请选择"占位项 → 不算已填
        // 但如果第一个 option 就是真实选项（无占位），selectedIndex > 0 才算
        // 这里采用：selectedIndex > 0 OR (selectedIndex === 0 且第一个 option.value 非空)
        if (sel.selectedIndex > 0) {
            answered[q] = true;
        } else if (sel.selectedIndex === 0 && sel.options.length > 0) {
            var firstOpt = sel.options[0];
            var firstVal = firstOpt ? (firstOpt.value || '') : '';
            var firstTxt = firstOpt ? ((firstOpt.textContent || '').trim()) : '';
            // 第一个 option 有 value 且不是 "请选择" 类提示 → 视为已选第一项
            if (firstVal && !/请选择|选择|---|^\s*$/.test(firstTxt)) {
                answered[q] = true;
            }
        }
    });

    // ---------- 3. 量表 / 评分（兜底：:checked 已在 1. 中命中；这里补 jqchecked 类检测） ----------
    var scaleSel = '[class*="rate"],[class*="star"],[class*="level"],[class*="score"],[class*="rating"]';
    document.querySelectorAll(scaleSel).forEach(function(area) {
        var host = area.closest ? area.closest('.field,.div_question,.q-item,li,.question,div[id^="div"]') : null;
        if (!host) return;
        var idm = (host.id || '').match(/div(\d+)/) || (host.id || '').match(/q(\d+)/);
        if (!idm) return;
        var q = parseInt(idm[1]);
        if (answered[q]) return;  // 已被 :checked 命中
        // 兜底：容器内有 .jqchecked / .checked / .on / .active 类的子项
        var hit = area.querySelector('.jqchecked, .checked, .on, .active');
        if (hit) {
            answered[q] = true;
        }
    });

    // ---------- 4. 填空 ----------
    var fillables = document.querySelectorAll(
        'input[type="text"], input[type="tel"], input[type="number"], input:not([type]), textarea'
    );
    var blankMulti = {};   // 多空填空（qN_M 文本框）：qN -> {total, filled}，循环后整题判定
    fillables.forEach(function(el) {
        if (el.disabled || el.readOnly) return;
        // v4.1：不可见的文本控件不是给人填的 —— 与 detect_questions 的同一条
        // 守卫（"真卷上量表每级的标注文字装在 display:none 的 textarea 里"）
        // 对齐。缺这条时，那种隐藏 textarea 里的标注文字会把**未答的量表题**
        // 报成已答，续填扫描直接把整题跳过，完整度自检也发现不了。
        if (el.offsetParent === null) return;
        // 选项自带的填空框（"其他____"）不是一道填空题。它的 id 形如 q2_6_text，
        // 下面那条宽松的 /q(\d+)/ 兜底匹配会把它归给第 2 题，于是"框里有字"
        // 就把整题报成已答 —— 而那一格属于哪个选项、有没有被勾中，全没人看。
        if (isOptionLevelBlank(el)) return;
        var id = el.id || '', name = el.name || '';
        // 多空填空的框（id/name 形如 q14_0）不能走下面那条宽松链：
        // /q(\d+)/ 会把它归给第 14 题，"第 0 格有字"就把整题报成已答 ——
        // 而平台对多空必答是**逐格**校验的。先按严格形态收进 blankMulti，
        // 循环结束后按"全部非空才算已答"整题判定（与矩阵的整题口径同形）。
        var mb = id.match(/^q(\d+)_(\d+)$/) || name.match(/^q(\d+)_(\d+)$/);
        if (mb) {
            var mq = parseInt(mb[1]);
            if (!blankMulti[mq]) blankMulti[mq] = { total: 0, filled: 0 };
            blankMulti[mq].total += 1;
            var mval = el.isContentEditable
                ? (el.innerText || '').trim()
                : (el.value || '').toString().trim();
            if (mval) blankMulti[mq].filled += 1;
            return;
        }
        var m = id.match(/^q(\d+)$/) || id.match(/^answerq(\d+)$/) ||
                name.match(/^q(\d+)$/) || id.match(/q(\d+)/);
        if (!m) {
            var parent = el.closest ? el.closest('[id*="div"]') : null;
            if (parent) {
                var pm = (parent.id || '').match(/div(\d+)/);
                if (pm) m = pm;
            }
        }
        if (!m) return;
        var q = parseInt(m[1]);

        var val = '';
        if (el.isContentEditable) {
            val = (el.innerText || '').trim();
        } else {
            val = (el.value || '').toString().trim();
        }
        if (val) {
            answered[q] = true;
        }
    });

    // ---------- 4b. 多空填空：≥2 框必须**全部**非空才算整题已答 ----------
    // 部分填过反而要 delete：续填语义是"整题重填"，留着半填的题去提交，
    // 换回来的是平台一句"第 N 题未答"。单框（total<2，如矩阵填空单行）保持
    // 第 4 步的逐框语义，不在这里改判。
    Object.keys(blankMulti).forEach(function(qs) {
        var q = parseInt(qs);
        var g = blankMulti[qs];
        if (g.total >= 2) {
            if (g.filled === g.total) answered[q] = true;
            else delete answered[q];
        } else if (g.filled > 0) {
            answered[q] = true;
        }
    });

    // ---------- 5. 矩阵（单选/多选）：每行都有 :checked 才算整题已答 ----------
    var matrixMap = {};  // qN -> { total: Set(rows), answered: Set(rows) }
    document.querySelectorAll('input[type="radio"], input[type="checkbox"]').forEach(function(r) {
        var m = (r.name || '').match(/^q(\d+)_(\d+)$/);
        if (!m) return;
        var qN = parseInt(m[1]);
        var rowN = parseInt(m[2]);
        if (!matrixMap[qN]) matrixMap[qN] = { total: {}, answered: {} };
        matrixMap[qN].total[rowN] = true;
        if (r.checked) {
            matrixMap[qN].answered[rowN] = true;
        }
    });
    Object.keys(matrixMap).forEach(function(qN) {
        var qi = parseInt(qN);
        var info = matrixMap[qN];
        var totalRows = Object.keys(info.total);
        var answeredRows = Object.keys(info.answered);
        // 矩阵的"已答"判定：所有行都有 :checked
        if (totalRows.length > 0 && answeredRows.length === totalRows.length) {
            // 不直接标记为已答，因为矩阵如果某行被检测出来但实际只有部分行选中，
            // 应当只跳过已选的行——简化：整题全选才算跳过；否则整题重填
            answered[qi] = true;
        } else if (answeredRows.length > 0) {
            // 部分行已答：从 answered 中移除，让 pipeline 整题重填
            // （pipeline 的 _answer_one_question 不支持部分行续填，简单起见整题重填）
            delete answered[qi];
        }
    });

    // ---------- 6. "其他____"没写字的题不算已答 ----------
    // 放在所有判定之后统一收口：量表兜底（第 3 步）也可能把同一题标成已答，
    // 而"勾了带填空的项却没写字"是更强的未答证据。跳过它去提交，换回来的是
    // 一个看不出原因的 unknown。
    Object.keys(blankPending).forEach(function(q) { delete answered[parseInt(q)]; });

    return JSON.stringify(Object.keys(answered).map(function(k) { return parseInt(k); }));
})();
    """)
    try:
        return set(int(x) for x in json.loads(raw))
    except (json.JSONDecodeError, TypeError, ValueError):
        return set()


# ============================================================================
#  整页形态诊断：一道题都没探测到时，先分清"这页没题"与"题在另一套 DOM 约定里"
# ============================================================================

# jQM 控件标记的计数。候选选择器按参数传进来（与 detect_platform_questions 同一写法），
# 免得 DOM 事实散在 JS 字符串字面量里，改一处漏一处。
_MOBILE_LAYOUT_JS = """
var sels = arguments[0], n = 0;
for (var i = 0; i < sels.length; i++) {
    try { n += document.querySelectorAll(sels[i]).length; } catch (_) {}
}
return n;
"""

# 至少要看到这么多处才出声。一两个 ``ui-*`` 在别的模板里也可能只是装饰，而真是移动端
# 投放的页面是几十处这个量级 —— 这条判据要的是"不误报"，不是"不漏报"。
_MOBILE_LAYOUT_MIN: int = 3

_mobile_layout_notice_sent = False


def mobile_layout_notice(driver: Any) -> str | None:
    """整页是移动端投放形态时的一行说明；不像 / 读不到 / 本进程已经说过 → ``None``。

    形状与 ``platforms.unsupported_url_notice`` 同一家族：**只提示、不拦停**。
    本工具的题目探测与作答注入按电脑端 DOM 约定写（``#fieldset1`` / ``input[name=qN]``），
    移动端投放（jQuery-Mobile 形态的模板）会一路走到"探测不到题目 → 整批失败"，而那句话
    把责任指向我们自己的适配质量和用户的网络 —— 两种原因的处置方式完全不同：一种要等
    改版，一种只要换一个链接。所以说出来。

    刻意**不**顺手去答它，也不给作答路径加第二套选择器：那等于把"本工具只跑 PC 形态"
    这条边界悄悄挪掉，而它现在是写在 README 里的。
    """
    global _mobile_layout_notice_sent
    if _mobile_layout_notice_sent:
        return None
    try:
        hits: Any = driver.execute_script(
            _MOBILE_LAYOUT_JS, list(WJX_MOBILE_LAYOUT_SELECTORS)
        )
    except TRANSIENT_DOM_EXCEPTIONS:
        return None
    except Exception as _e:
        raise_non_recoverable(_e)
        # 这只是"多说一句话"：它自己出问题绝不改变本轮判定
        return None
    try:
        # Selenium 把 JS 的 null / '' 翻成 None / ''，把 bool 翻成 0/1 —— 读不出整数
        # 就是"没有这个信号"，不猜
        count = int(hits)
    except (TypeError, ValueError):
        return None
    if count < _MOBILE_LAYOUT_MIN:
        return None
    _mobile_layout_notice_sent = True
    return (
        f"[布局] 一道题都没探测到，但不是页面没加载、也不是网络问题：这一页是**移动端投放形态**"
        f"（jQuery-Mobile 那一套 —— .ui-radio / .ui-checkbox / .ui-input-text 命中 {count} 处），"
        "本工具只适配了电脑端 DOM，没有适配它 —— "
        "换 PC 版链接（/jq/ 那种，或分享里的「电脑端地址」）再跑一次就有了"
    )


def reset_mobile_layout_notice() -> None:
    """清空"已提示过"标记（仅测试用，与 ``crosscheck.reset_reported_drift`` 同角色）。"""
    global _mobile_layout_notice_sent
    _mobile_layout_notice_sent = False


# ============================================================================
#  提交前协议诊断：那个框不在题目容器里，逐题探测看不见它
# ============================================================================

# 只找**没勾的**：勾上了就没必要说话。命中条件两条路 —— 平台那个固定 id，
# 或者"不在题目容器里 + 相邻文案含关键词"的兜底。后一条必须带容器条件，
# 否则"我同意接收后续邮件"这种正经多选题的选项也会被报成协议框。
#
# 两条路之间还要按元素去重（JS 里的 ``already()``）：`#checkxiexi` 的相邻文案本来就
# 写着同意与协议，不去重就会被各数一次，于是提示说"2 处"而页面上只有一处。
# 这条是 E2E 真跑出来的，不是设想出来的（fixture 见 tests/fixtures/mock_wjx_consent_box.html）。
_CONSENT_JS = """
var ids = arguments[0], words = arguments[1];
function labelOf(el) {
    if (el.id) {
        var lb = document.querySelector('label[for="' + el.id + '"]');
        if (lb) return lb.textContent || '';
    }
    if (el.closest) {
        var p = el.closest('label');
        if (p) return p.textContent || '';
    }
    var sib = el.nextElementSibling;
    if (sib && sib.tagName === 'LABEL') return sib.textContent || '';
    return '';
}
function inQuestion(el) {
    if (!el.closest) return false;
    return !!(el.closest('#fieldset1') || el.closest('div[topic]'));
}
var hits = [], picked = [], i, k;
function already(el) {
    for (var j = 0; j < picked.length; j++) { if (picked[j] === el) return true; }
    return false;
}
for (i = 0; i < ids.length; i++) {
    var byId = document.getElementById(ids[i]);
    if (byId && byId.type === 'checkbox' && !byId.checked) {
        picked.push(byId);
        hits.push('#' + ids[i]);
    }
}
var boxes = document.querySelectorAll('input[type="checkbox"]');
for (i = 0; i < boxes.length; i++) {
    var el = boxes[i];
    if (el.checked || already(el) || inQuestion(el)) continue;
    var text = (labelOf(el) || '') + ' ' + (el.value || '');
    for (k = 0; k < words.length; k++) {
        if (text.indexOf(words[k]) >= 0) { hits.push('文案含「' + words[k] + '」'); break; }
    }
}
if (!hits.length) return null;
return JSON.stringify({n: hits.length, where: hits[0]});
"""

_consent_notice_sent = False


def consent_notice(driver: Any) -> str | None:
    """提交区有未勾选的隐私协议框时的一行说明；没有 / 读不到 / 说过一次 → ``None``。

    形状与 ``mobile_layout_notice`` 同一家族：**只提示、不拦停**。这类框挂在提交区、
    不在 ``#fieldset1`` 的题目容器里，所以逐题探测、完整度自检、结构对拍三道都看不见它
    —— 症状是"题题都填了、点提交没反应"，而原因不在我们任何一道判据的射程里。

    刻意**不**顺手去勾它。代被调查者签署隐私协议与替他答一道题不是同一件事：后者是我们
    本来就在做的模拟作答，前者是一个只有真人能行使的同意动作。同类工具把这一步叫
    "协议秒签"，我们不跟着走 —— 与"只接管 ``alert``、不替页面回答 ``confirm``"是同一条线
    （见 ``interactions/_scripts.py``）。

    也不拦停：兜底那条判据是文案关键词，认错的代价是一单本来能交成的问卷被判失败，
    比多说一句废话重得多（``completeness`` 那句"宁可少拦，不能拦错"在这里同样成立）。
    """
    global _consent_notice_sent
    if _consent_notice_sent:
        return None
    try:
        raw: Any = driver.execute_script(
            _CONSENT_JS, list(WJX_CONSENT_IDS), list(WJX_CONSENT_KEYWORDS)
        )
    except TRANSIENT_DOM_EXCEPTIONS:
        return None
    except Exception as _e:
        raise_non_recoverable(_e)
        # 这只是一句提醒：它自己出问题绝不改变本轮判定
        return None
    if not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
        count = int(parsed["n"])
        where = str(parsed["where"])
    except (TypeError, ValueError, KeyError):
        return None
    if count <= 0:
        return None
    _consent_notice_sent = True
    return (
        f"[协议] 提交区有 {count} 处**没勾**的隐私协议同意框（{where}）—— "
        "本工具不代勾：签协议是只有真人能做的动作。这一版仍会照常点提交，"
        "平台大概率把它弹回来（不是网络问题，也不是探测漏题 —— 上面几道自检都说没有）"
    )


def reset_consent_notice() -> None:
    """清空"已提示过"标记（仅测试用，与 ``reset_mobile_layout_notice`` 同角色）。"""
    global _consent_notice_sent
    _consent_notice_sent = False
