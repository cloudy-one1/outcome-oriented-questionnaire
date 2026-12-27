/* Web 控制台的前端逻辑。
 *
 * 刻意不引入构建步骤与框架：单文件、原生 DOM、ES2019。
 * 状态是服务端说了算 —— 这里只做渲染与投递，任何"看起来对"的判断都要回到
 * /api/state 或 SSE 事件，避免两个界面各存一份真相。
 *
 * 动效只有三处，且都是短促的：数字滚动、进度条补间、表格逐行入场。
 * 系统开了"减少动效"时全部直接落终值（styles.css 里也有一份兜底）。
 */

(function () {
  "use strict";

  var DUR_BASE = 220;
  var STAGGER = 18;
  var STAGGER_MAX = 24;
  var LOG_CAP = 800;

  // 减少动效不只在加载时问一次：长跑常常一开就是几小时，用户中途在系统里
  // 切了这个开关，界面应当立刻跟上 —— 动画是装饰，用户的偏好在任何时刻都是对的。
  var motionQuery = window.matchMedia
    ? window.matchMedia("(prefers-reduced-motion: reduce)")
    : null;
  var reduceMotion = motionQuery ? motionQuery.matches : false;
  if (motionQuery) {
    var onMotionChange = function (e) { reduceMotion = e.matches; };
    if (motionQuery.addEventListener) { motionQuery.addEventListener("change", onMotionChange); }
    else if (motionQuery.addListener) { motionQuery.addListener(onMotionChange); } // 旧 Safari/Edge
  }

  var els = {};
  var state = null;
  var lastLogLine = 0;
  var stream = null;
  var fieldTimers = {};
  var selectedRun = null;
  var runsLoaded = false;
  var tableSig = "";
  var shownConfirmId = null;

  function $(id) { return document.getElementById(id); }

  function cacheElements() {
    ["url", "count", "count-minus", "count-plus", "browser", "use-uc",
     "no-record-text", "manual-submit", "quota", "fallback-locate", "btn-detect", "btn-export", "btn-save-default",
     "file-import", "file-qr", "settings-note", "table-body", "table-empty",
     "table-meta", "status", "status-text", "line-count", "log-scroll",
     "log-gutter", "log-lines", "btn-run", "btn-stop", "pct", "rounds",
     "progress", "progress-fill", "ok-count", "fail-count", "conn",
     "tab-run", "tab-history", "view-run", "view-history",
     "btn-hist-refresh", "btn-export-runs", "btn-export-answers",
     "hist-meta", "btn-purge", "purge-note", "purge-ask", "purge-ask-text",
     "btn-purge-yes", "btn-purge-no", "runs-body", "runs-empty", "runs-meta",
     "answers-body", "answers-empty", "ans-meta",
     "confirm-dialog", "confirm-title", "confirm-message",
     "confirm-yes", "confirm-no"
    ].forEach(function (id) { els[id] = $(id); });
  }

  function reduced() { return reduceMotion; }

  // ------------------------------------------------------------ 服务端通信

  function api(path, body) {
    var init = { headers: { "Content-Type": "application/json" } };
    if (body !== undefined) {
      init.method = "POST";
      init.body = JSON.stringify(body);
    }
    return fetch(path, init).then(function (resp) {
      return resp.json().catch(function () {
        return { ok: false, error: "HTTP " + resp.status + " 没有返回 JSON" };
      }).then(function (payload) {
        if (!resp.ok || payload.ok === false) {
          throw new Error(payload.error || ("HTTP " + resp.status));
        }
        return payload;
      });
    });
  }

  function fail(err) {
    showNote(err && err.message ? err.message : String(err));
  }

  function showNote(text) {
    els["settings-note"].textContent = text || "";
  }

  function sendField(name, value) {
    edits = edits.catch(function () {}).then(function () {
      return api("/api/field", { name: name, value: value });
    }).then(function (r) { render(r.state); });
    edits.catch(fail);
  }

  function queueField(name, value) {
    var wait = name === "url" ? 400 : 0;
    clearTimeout(fieldTimers[name]);
    $("preset-preview").hidden = true;
    if (!wait) { sendField(name, value); return; }
    fieldTimers[name] = setTimeout(function () { sendField(name, value); }, wait);
  }

  // ------------------------------------------------------------ SSE

  function openStream() {
    if (stream) { stream.close(); }
    stream = new EventSource("/api/events");
    stream.addEventListener("hello", function (e) {
      setConn("ok");
      render(JSON.parse(e.data));
    });
    stream.addEventListener("state", function (e) { render(JSON.parse(e.data)); });
    stream.addEventListener("status", function (e) {
      var p = JSON.parse(e.data);
      paintStatus(p.text, p.tone);
    });
    stream.addEventListener("progress", function (e) { paintProgress(JSON.parse(e.data)); });
    stream.addEventListener("log", function (e) { appendLog([JSON.parse(e.data)]); });
    stream.addEventListener("questions", function (e) {
      var p = JSON.parse(e.data);
      renderTable(p.rows || []);
      // 表头计数跟着表一起走：等下一个 state 事件的话，探测完之后卡片上会
      // 挂着"未探测"好几秒 —— 与"点了没反应"同一类读不出来的状态。
      els["table-meta"].textContent = p.count ? p.count + " 题" : "未探测";
    });
    stream.addEventListener("gap", function () {
      // 事件被丢弃过：回到唯一真相源，别猜中间状态
      refresh();
    });
    stream.onerror = function () { setConn("lost"); };
  }

  function setConn(kind) {
    els.conn.dataset.state = kind === "lost" ? "lost" : "ok";
    els.conn.textContent = kind === "lost"
      ? "与服务器的连接中断，正在自动重连……长跑不会因此停止。"
      : "本机服务已连接（只监听 127.0.0.1，关掉本页不会中断运行）。";
  }

  function refresh() {
    api("/api/state").then(function (r) {
      render(r.state);
      return api("/api/log?since=" + lastLogLine);
    }).then(function (r) { appendLog(r.lines, true); })
      .catch(function () { setConn("lost"); });
  }

  // ------------------------------------------------------------ 渲染

  function render(next) {
    if (!next) { return; }
    // 只接受比已渲染更新的快照：HTTP 响应可能带着比 SSE 更旧的界面回来。
    // 成立的前提是"号和内容在同一次加锁里定下来"（session.emit_state），
    // 否则一份同号但更新的响应会被这一行吞掉。
    if (state && next.rev && state.rev && next.rev <= state.rev) { return; }
    var wasRunning = state ? !!state.running : false;
    state = next;
    fillForm(state.form);
    paintStatus(state.status, state.status_tone);
    paintAvailability(state.availability, state.busy, state.running);
    paintCounts(state.counts);
    els["line-count"].textContent = state.log_lines + " lines";
    els["table-meta"].textContent = state.questions
      ? state.questions + " 题" : "未探测";
    $("preset-status").textContent = (state.pending_config || []).length ?
      " 待匹配 " + state.pending_config.map(function (i) {
        return "Q" + i + " " + ((state.pending_reasons || {})[i] || "请核对预设");
      }).join("，") : "";
    paintAttempts(state.attempts);
    if (state.table) { renderTable(state.table); }
    paintConfirm(state.confirms);
    if (wasRunning && !state.running) { retireRuns(); }
  }

  function retireRuns() {
    // 批次结束是历史栏唯一的作废时机。停在历史栏上的人（刷新按钮就在那一栏）
    // 不该看到上一批的数字 —— 桌面版是在 on_run_finished 里顺手刷的，这里等价。
    runsLoaded = false;
    if (!els["view-history"].hidden) { loadRuns(); }
  }

  function fillForm(form) {
    setIfDifferent(els.url, form.url);
    setIfDifferent(els.count, String(form.count));
    setIfDifferent(els["use-uc"], form.use_uc);
    setIfDifferent(els["no-record-text"], form.no_record_text);
    setIfDifferent(els["manual-submit"], form.manual_submit);
    setIfDifferent(els["quota"], form.quota);
    $("budget-label").hidden = !form.quota;
    $("max-attempts").placeholder = "默认 " + (2 * form.count);
    setIfDifferent($("max-attempts"), form.max_attempts);
    setIfDifferent(els["fallback-locate"], form.fallback_locate);
    if (els.browser.options.length === 0) {
      ["edge", "chrome"].forEach(function (b) {
        var opt = document.createElement("option");
        opt.value = b;
        opt.textContent = b === "edge" ? "Edge" : "Chrome";
        els.browser.appendChild(opt);
      });
    }
    setIfDifferent(els.browser, form.browser);
    els["use-uc"].disabled = form.browser !== "chrome";
  }

  function setIfDifferent(el, value) {
    if (!el) { return; }
    if (el.type === "checkbox") {
      if (el.checked !== !!value) { el.checked = !!value; }
      return;
    }
    if (el.value !== String(value === undefined ? "" : value)) { el.value = value; }
  }

  function paintStatus(text, tone) {
    els["status-text"].textContent = text;
    els.status.dataset.tone = tone || "neutral";
    els["status-text"].classList.toggle("is-shimmer", tone === "running");
  }

  function paintAvailability(avail, busy, running) {
    var detectable = !!avail.selenium;
    els["btn-detect"].disabled = !detectable || running || busy.indexOf("detect") >= 0;
    // v4.2 全面审查 P1-3：运行中禁用配置导入 —— 服务端同刻也直接拒绝（按钮
    // 禁用只挡得住鼠标，挡不住直接打 API），双保险防"一批答案混用两份配置"。
    els["file-import"].disabled = !avail.config_io || running;
    els["btn-export"].disabled = !avail.config_io;
    els["btn-save-default"].disabled = !avail.config_io;
    els["btn-run"].disabled = running || busy.indexOf("detect") >= 0;
    els["btn-stop"].disabled = !running;
    if (!avail.config_io) {
      showNote("未加载 src/config_io：配置导入/导出不可用。");
    } else if (!avail.selenium) {
      showNote("未加载 selenium：探测与运行不可用，请 pip install -r requirements.txt。");
    }
  }

  function paintCounts(c) {
    rollNumber(els["ok-count"], c.success);
    rollNumber(els["fail-count"], c.fail);
    els.rounds.textContent = c.round + " / " + c.total;
    var pct = c.total ? Math.min(100, c.round / c.total * 100) : 0;
    els.pct.textContent = pct.toFixed(1) + "%";
    els["progress-fill"].style.width = Math.min(100, pct) + "%";
    els.progress.setAttribute("aria-valuenow", String(Math.round(pct)));
  }

  function paintAttempts(a) {
    $("attempt-count").textContent = a && a.limit ?
      "尝试 " + a.used + " / " + a.limit + " · 未知 " + a.unknown + "（计入失败）" : "";
  }

  function paintProgress(p) { paintAttempts(p.attempts); paintCounts({
    success: p.success, fail: p.fail, round: p.round, total: p.total
  }); }

  // 数字滚动（react-bits 的 CountUp 观念）：只补显示值，真值始终在服务端
  function rollNumber(el, target) {
    var from = parseInt(el.textContent, 10);
    if (isNaN(from)) { from = 0; }
    // 每次调用都作废上一个动画。两条 rAF 交错写同一个元素时，先起的那条会把
    // 后一个值**倒回去** —— headless 实测到"✓ 成功"在 2 → 1 → 2 之间跳，
    // 而这是整块界面上最该可信的数字。
    var token = {};
    el.__roll = token;
    if (reduced() || from === target) { el.textContent = String(target); return; }
    var start = performance.now();
    function finish() {
      if (el.__roll !== token) { return; }
      el.textContent = String(target);
    }
    function tick(now) {
      if (el.__roll !== token) { return; }      // 已被更新的一次调用取代
      var t = Math.min(1, (now - start) / DUR_BASE);
      var eased = 1 - Math.pow(1 - t, 3);
      el.textContent = String(Math.round(from + (target - from) * eased));
      if (t < 1) { requestAnimationFrame(tick); }
      else { el.textContent = String(target); }
    }
    requestAnimationFrame(tick);
    // 兜底：rAF 在不合成画面的场合（headless、后台标签页）会不再回调，
    // 上面那条链就永远停在中间值。动画是装饰，**数字是对的**才是契约，
    // 所以到点无条件落终值。
    setTimeout(finish, DUR_BASE + 80);
  }

  var tableStructure;
  function rowCaption(row) {
    var text = (row.title || "Q" + row.q) + " · " + (row.source || "默认");
    return Array.isArray(row.choices) && row.choices.length
      ? text + " · " + row.choices.join(" / ") : text;
  }

  function renderTable(rows) {
    // 同一张表不重建。表是"服务端推什么就长什么样"，而服务端在一批事件里会推两次
    // 同样的行（探测的 questions 事件 + 紧随其后的 state 快照）：重建会吃掉焦点与
    // 敲到一半的文本，还会把逐行入场动画重播一遍。
    var sig = "";
    for (var n = 0; n < rows.length; n++) {
      var r = rows[n];
      sig += "\u0001" + [r.q, r.type, r.n, r.label, r.text, r.source, r.title, JSON.stringify(r.choices)].join("\u0002");
    }
    if (sig === tableSig) { return; }
    tableSig = sig;
    $("preset-preview").hidden = true;
    var body = els["table-body"];
    var structure = JSON.stringify(rows.map(function (row) {
      return [row.q, row.type, row.n, row.label, row.title, row.choices];
    }));
    if (structure === tableStructure) {
      rows.forEach(function (row, i) {
        var line = body.children[i];
        var input = line.querySelector("input");
        if (!input.dataset.dirty) { input.value = row.text || ""; }
        line.querySelector("small").textContent = rowCaption(row);
      });
      return;
    }
    tableStructure = structure;
    body.textContent = "";
    els["table-empty"].hidden = rows.length > 0;
    var staggered = rows.length <= STAGGER_MAX && !reduced();
    rows.forEach(function (row, i) {
      var line = document.createElement("div");
      line.className = "table-row";
      line.setAttribute("role", "row");
      if (staggered) { line.style.animationDelay = (i * STAGGER) + "ms"; }

      line.appendChild(cell("cell-q", "Q" + row.q));
      var kind = pillKind(row.type);
      var pillCell = document.createElement("div");
      var pill = document.createElement("span");
      pill.className = "pill";
      pill.dataset.kind = kind;
      pill.textContent = row.label;
      pillCell.appendChild(pill);
      line.appendChild(pillCell);
      line.appendChild(cell("cell-n", row.n));

      var inputCell = document.createElement("div");
      inputCell.className = "cell-text";
      var input = document.createElement("input");
      input.type = "text";
      input.value = row.text || "";
      input.dataset.q = String(row.q);
      input.setAttribute("aria-label", "第 " + row.q + " 题权重");
      input.addEventListener("input", function () {
        input.dataset.dirty = "true";
        $("preset-preview").hidden = true;
      });
      input.addEventListener("change", onWeightEdit);
      var caption = document.createElement("small");
      caption.textContent = rowCaption(row);
      inputCell.appendChild(caption);
      inputCell.appendChild(input);
      line.appendChild(inputCell);
      body.appendChild(line);
    });
  }

  function cell(cls, text) {
    var el = document.createElement("div");
    el.className = cls;
    el.textContent = text;
    return el;
  }

  function pillKind(type) {
    var t = String(type || "").toLowerCase();
    if (t.indexOf("matrix_multi") >= 0) { return "matrix_multi"; }
    if (t.indexOf("matrix") >= 0) { return "matrix"; }
    if (t === "multi" || t === "checkbox") { return "multi"; }
    if (t === "text" || t === "textarea" || t === "fillblank" || t === "input") { return "text"; }
    if (t === "sort" || t === "ordering" || t === "rank") { return "sort"; }
    return t;
  }

  var edits = Promise.resolve();
  function onWeightEdit(ev) {
    var texts = {};
    var field = ev.target;
    var value = field.value;
    texts[field.dataset.q] = value;
    edits = edits.catch(function () {}).then(function () {
      return api("/api/weights", {texts: texts});
    }).then(function (r) {
      if (field.value === value) { delete field.dataset.dirty; }
      render(r.state);
    });
    edits.catch(fail);
  }


  // ------------------------------------------------------------ 日志

  function appendLog(lines, replaceAll) {
    if (!lines || !lines.length) { return; }
    if (replaceAll) {
      els["log-lines"].textContent = "";
      els["log-gutter"].textContent = "";
      lastLogLine = 0;
    }
    var gutter = els["log-gutter"];
    var holder = els["log-lines"];
    lines.forEach(function (row) {
      if (row.n <= lastLogLine) { return; }
      lastLogLine = row.n;
      var num = document.createElement("div");
      num.textContent = pad4(row.n);
      gutter.appendChild(num);

      var line = document.createElement("div");
      line.className = "log-line";
      line.dataset.tag = row.tag;
      var prompt = document.createElement("span");
      prompt.className = "prompt";
      prompt.textContent = "❯";
      var ts = document.createElement("span");
      ts.className = "ts";
      ts.textContent = row.ts;
      var body = document.createElement("span");
      body.className = "body";
      body.textContent = " " + row.text;
      line.appendChild(prompt);
      line.appendChild(ts);
      line.appendChild(body);
      holder.appendChild(line);
    });
    while (holder.children.length > LOG_CAP) {
      holder.removeChild(holder.firstChild);
      gutter.removeChild(gutter.firstChild);
    }
    els["line-count"].textContent = lastLogLine + " lines";
    var scroller = els["log-scroll"];
    var nearBottom = scroller.scrollHeight - scroller.scrollTop
      - scroller.clientHeight < 60;
    if (nearBottom) { scroller.scrollTop = scroller.scrollHeight; }
  }

  function pad4(n) { return ("    " + n).slice(-4); }

  // ---------------------------------------------------------- 确认对话框
  //
  // 内容只来自服务端快照里的 confirms，前端不另存一份"问题"。
  // 因此断线重连、刷新页面、服务端超时撤下，全都由同一个 render 收敛。

  function paintConfirm(confirms) {
    var dlg = els["confirm-dialog"];
    var first = (confirms || [])[0];
    if (!first) {
      shownConfirmId = null;
      if (dlg.open) { dlg.close(); }
      return;
    }
    if (shownConfirmId === first.id) { return; }
    shownConfirmId = first.id;
    var resume = first.title === "断点续传";
    $("confirm-new").hidden = !resume;
    els["confirm-yes"].textContent = resume ? "继续上次" : "确定";
    els["confirm-yes"].disabled = resume && first.message.indexOf("不可续传") >= 0;
    els["confirm-title"].textContent = first.title;
    els["confirm-message"].textContent = first.message;
    if (!dlg.open) { dlg.showModal(); }
  }

  function answerConfirm(accept) {
    var id = shownConfirmId;
    if (!id) { return; }
    shownConfirmId = null;              // 连点两下不该发出两次答案
    api("/api/confirm", { id: id, accept: accept })
      .then(function (r) { paintConfirm(r.state.confirms); })
      .catch(function (err) {
        showNote(err && err.message ? err.message : String(err));
        refresh();                      // 答案没送达：回到唯一真相源再判一次
      });
  }

  // ------------------------------------------------------------ 历史记录
  //
  // 这一栏里的文本大部分**来自被抓取的页面**（问卷 URL、报错信息、下拉选项文案），
  // 所以一律走 textContent；任何一处 innerHTML 都等于给自己做一个 XSS 入口。

  function setPurgeNote(text, kind) {
    els["purge-note"].textContent = text || "";
    els["purge-note"].dataset.state = kind || "";
  }

  function switchView(which) {
    var showHistory = which === "history";
    els["view-run"].hidden = showHistory;
    els["view-history"].hidden = !showHistory;
    els["tab-run"].setAttribute("aria-selected", showHistory ? "false" : "true");
    els["tab-history"].setAttribute("aria-selected", showHistory ? "true" : "false");
    if (showHistory && !runsLoaded) { loadRuns(); }
  }

  function loadRuns() {
    runsLoaded = true;
    return api("/api/history/runs").then(function (r) {
      paintRuns(r);
    }).catch(function (err) {
      runsLoaded = false;
      setPurgeNote("读批次失败：" + (err.message || err), "fail");
    });
  }

  function paintRuns(r) {
    renderRuns(r.runs || []);
    var s = r.stats || {};
    els["hist-meta"].textContent = s.total_runs
      ? (s.total_runs + " 批 · 成功率 " + Math.round((s.success_rate || 0) * 100) + "%")
      : "空库";
  }

  var pendingReview = null;
  var detailVersion = 0;
  function renderReview(runId, summary) {
    var pending = summary.pending;
    var panel = $("replay-review");
    panel.hidden = !pending;
    pendingReview = null;
    if (pending) {
      var enabled = pending.status === "interrupted" || pending.status === "failed";
      var label = "批次 #" + runId + " · 第 " + pending.attempt + " 次尝试 · 数据第 " +
        pending.source_row + " 行";
      $("review-pending").textContent = label + (enabled ? " 待核对" : " · 请等待批次停止并刷新");
      $("review-success").disabled = $("review-failed").disabled = !enabled;
      if (enabled) { pendingReview = {runId:runId, label:label, pending:pending}; }
    }
    $("review-log").textContent = (summary.reviews || []).map(function (r) {
      return r.reviewed_at + " UTC · 第 " + r.submission_index + " 次尝试（数据第 " +
        r.source_row + " 行）人工核对：" + outcomeNames[r.previous_status] + " → " +
        outcomeNames[r.decision];
    }).join("，");
  }

  function reviewReplay(decision) {
    var item = pendingReview;
    if (!item || item.runId !== selectedRun) { return; }
    var action = decision === "success" ? "记为成功并计入已完成行" : "记为失败并保留该行";
    if (!window.confirm(item.label + "。已查验接收记录，确认" + action + "？核对结论不能重复修改。")) {
      return;
    }
    $("review-success").disabled = $("review-failed").disabled = true;
    api("/api/history/review", {run_id:item.runId, attempt:item.pending.attempt,
      source_row:item.pending.source_row, decision:decision, confirmed:true}).then(function () {
        if (item.runId !== selectedRun) { runsLoaded = false; return; }
        return loadRuns().then(function () {
          var line = document.querySelector('.run-row[data-id="' + item.runId + '"]');
          if (line) { selectRun(item.runId, line); }
        });
      }).catch(function (err) {
        setPurgeNote("核对失败，请刷新历史。" + err.message, "fail");
      });
  }

  function renderRuns(runs) {
    detailVersion++;
    renderReview(null, {});
    selectedRun = null;
    $("export-selected").disabled = true;
    $("attempt-summary").textContent = "";
    $("attempt-list").textContent = "";
    renderAnswers([]);
    var body = els["runs-body"];
    body.textContent = "";
    els["runs-empty"].hidden = runs.length > 0;
    els["runs-meta"].textContent = runs.length ? runs.length + " 批" : "";
    var staggered = runs.length <= STAGGER_MAX && !reduced();
    runs.forEach(function (run, i) {
      var line = document.createElement("div");
      line.className = "table-row run-row";
      line.dataset.id = run.id;
      line.setAttribute("role", "row");
      if (staggered) { line.style.animationDelay = (i * STAGGER) + "ms"; }
      line.appendChild(cell("cell-id", String(run.id)));
      line.appendChild(cell("cell-mono", run.started_at || ""));
      var st = document.createElement("div");
      var pill = document.createElement("span");
      pill.className = "st-" + (run.status || "");
      pill.textContent = run.status || "";
      st.appendChild(pill);
      line.appendChild(st);
      line.appendChild(cell("cell-n", String(run.total_submissions)));
      line.appendChild(cell("cell-n",
        (run.success_count || 0) + " / " + (run.fail_count || 0)));
      line.appendChild(cell("cell-url", run.survey_url || ""));
      if (run.error_message && run.error_message.indexOf("[分页]") === 0) {
        line.dataset.pageError = run.error_message;
      }
      line.addEventListener("click", function () { selectRun(run.id, line); });
      body.appendChild(line);
    });
  }

  var outcomeNames = {success:"成功", failed:"失败", unknown:"未知", unrecorded:"未记录"};
  function selectRun(runId, row) {
    selectedRun = runId;
    var version = ++detailVersion;
    renderReview(null, {});
    $("attempt-summary").textContent = $("attempt-list").textContent = "";
    $("manual-note").hidden = true;
    $("export-selected").disabled = false;
    els["view-history"].querySelectorAll(".run-row").forEach(function (n) {
      n.setAttribute("aria-selected", n === row ? "true" : "false");
    });
    els["ans-meta"].textContent = "读取中…";
    els["answers-body"].textContent = "";
    api("/api/history/answers?run_id=" + encodeURIComponent(runId) +
        ($("success-only").checked ? "&success_only=1" : ""))
      .then(function (r) {
        if (runId !== selectedRun || version !== detailVersion) { return; }
        renderReview(runId, r.summary || {});
        var summary = r.summary || {}, totals = summary.totals, results = summary.statuses || {};
        $("attempt-summary").textContent = totals && Object.keys(results).length ?
          "成功 " + totals.success + " · 失败 " + totals.failed + " · 未知 " + totals.unknown +
          (summary.reason === "exhausted" ? " · 上限耗尽，目标未达成" : "") : "没有逐次记录，无法拆分";
        if (row && row.dataset.pageError) {
          $("attempt-summary").textContent += " · " + row.dataset.pageError;
        }
        $("attempt-list").textContent = Object.keys(results).map(function (idx) {
          return "#" + idx + " " + outcomeNames[results[idx]];
        }).join("，");
        renderAnswers(r.answers || []);
      })
      .catch(function (err) {
        els["ans-meta"].textContent = "";
        setPurgeNote("读明细失败：" + (err.message || err), "fail");
      });
  }

  function renderAnswers(answers) {
    $("manual-note").hidden = !answers.some(function (a) {
      return a.answer_source === "manual_observed" || a.answer_source === "manual_unverified";
    });
    els["answers-empty"].hidden = answers.length > 0;
    els["ans-meta"].textContent = answers.length
      ? answers.length + " 条" : "无明细";
    var body = els["answers-body"];
    body.textContent = "";
    var staggered = answers.length <= STAGGER_MAX && !reduced();
    answers.forEach(function (a, i) {
      var line = document.createElement("div");
      line.className = "table-row ans-row";
      line.setAttribute("role", "row");
      if (staggered) { line.style.animationDelay = (i * STAGGER) + "ms"; }
      line.appendChild(cell("cell-n", String(a.submission_index) + " " +
        (outcomeNames[a.final_status] || "未记录")));
      if (a.answer_source === "manual_observed") {
        line.title = "人工提交时页面读数，未核对接收方存档";
        line.firstChild.textContent += "†";
      } else if (a.answer_source === "manual_unverified") {
        line.title = "填写时记录，人工提交的最终值未核实";
        line.firstChild.textContent += "*";
      }
      line.appendChild(cell("cell-id", "Q" + a.question_number));
      line.appendChild(cell("cell-mono", a.question_type || ""));
      var receipt = a.write_status === "confirmed" ? "已确认" :
        a.write_status === "unconfirmed" ? "未确认" : "未记录";
      line.appendChild(cell(a.write_status === "unconfirmed" ? "receipt-warn" : "cell-mono", receipt));
      line.appendChild(cell("cell-mono", a.options_selected || ""));
      line.appendChild(cell("cell-url", a.text_answer || ""));
      line.appendChild(cell("cell-n", (a.elapsed_ms || 0) + "ms"));
      body.appendChild(line);
    });
  }

  function filenameOf(header) {
    if (!header) { return ""; }
    var star = /filename\*=UTF-8''([^;]+)/i.exec(header);
    if (star) {
      try { return decodeURIComponent(star[1]); } catch (e) { return ""; }
    }
    var plain = /filename="?([^";]+)"?/i.exec(header);
    return plain ? plain[1] : "";
  }

  function downloadCsv(kind, runId) {
    setPurgeNote("正在导出 " + kind + " …", "busy");
    fetch("/api/history/export?kind=" + encodeURIComponent(kind) +
          (runId ? "&run_id=" + encodeURIComponent(runId) : "") +
          (kind === "answers" && $("success-only").checked ? "&success_only=1" : ""))
      .then(function (resp) {
        if (!resp.ok) {
          return resp.json().catch(function () { return {}; })
            .then(function (p) { throw new Error(p.error || ("HTTP " + resp.status)); });
        }
        var name = filenameOf(resp.headers.get("Content-Disposition"))
          || ("history_" + kind + ".csv");
        return resp.blob().then(function (b) { return { blob: b, name: name }; });
      })
      .then(function (r) {
        download(r.blob, r.name);
        setPurgeNote("已导出 " + r.name, "");
      })
      .catch(function (err) { setPurgeNote(String(err.message || err), "fail"); });
  }

  // 一次性凭据：预览发一张，确认用掉一张；本地也只在"刚预览过"的那一次有效
  var purgeToken = null;

  function hidePurgeAsk() {
    purgeToken = null;
    els["purge-ask"].hidden = true;
  }

  function askPurge() {
    els["btn-purge"].disabled = true;
    setPurgeNote("正在统计范围…", "busy");
    api("/api/history/purge", {}).then(function (r) {
      if (!r.count) {
        hidePurgeAsk();
        setPurgeNote("没有 " + r.days + " 天前的批次，无需清理。", "");
        return;
      }
      purgeToken = r.token;
      els["purge-ask-text"].textContent =
        "将删除 " + r.count + " 条 " + r.days + " 天前的批次（连带它们的逐题答案），不可恢复。确认？";
      els["purge-ask"].hidden = false;
      setPurgeNote("", "");
    }).catch(function (err) {
      setPurgeNote(String(err.message || err), "fail");
    }).finally(function () {
      els["btn-purge"].disabled = false;
    });
  }

  function confirmPurge() {
    if (!purgeToken) { return; }
    var token = purgeToken;
    purgeToken = null;              // 先清：连点两下不该发出两次确认
    els["btn-purge-yes"].disabled = true;
    api("/api/history/purge", { token: token }).then(function (r) {
      hidePurgeAsk();
      setPurgeNote("已删除 " + r.removed + " 条批次", "");
      render(r.state);
      return loadRuns();
    }).catch(function (err) {
      setPurgeNote(String(err.message || err), "fail");
    }).finally(function () {
      els["btn-purge-yes"].disabled = false;
    });
  }

  // ------------------------------------------------------------ 动作

  function bindActions() {
    $("review-success").addEventListener("click", function () { reviewReplay("success"); });
    $("review-failed").addEventListener("click", function () { reviewReplay("failed"); });
    $("preview-preset").addEventListener("click", function () {
      edits.then(function () { return api("/api/config/export", {name:"preview"}); })
        .then(function (doc) {
          $("preset-json").textContent = JSON.stringify(doc.config, null, 2);
          $("preset-preview").hidden = false;
          $("preset-preview").open = true;
        }).catch(fail);
    });
    $("confirm-new").addEventListener("click", function () { answerConfirm("new"); });
    $("max-attempts").addEventListener("change", function () {
      sendField("max_attempts", this.value);
    });
    $("success-only").addEventListener("change", function () {
      if (selectedRun) { selectRun(selectedRun, document.querySelector(".run-row[aria-selected=true]")); }
    });
    $("export-selected").addEventListener("click", function () {
      if (selectedRun) { downloadCsv("answers", selectedRun); }
    });
    $("clear-preset").addEventListener("click", function () {
      if (window.confirm("清除导入预设和已编辑值，恢复默认规则？")) {
        $("preset-preview").hidden = true;
        api("/api/config/import", {content:'{"config":{}}', clear:true})
          .then(function (r) { render(r.state); }).catch(fail);
      }
    });
    els.url.addEventListener("change", function () { queueField("url", els.url.value); });
    els.url.addEventListener("blur", function () { queueField("url", els.url.value); });
    els.count.addEventListener("change", function () { queueField("count", els.count.value); });
    els.browser.addEventListener("change", function () { sendField("browser", els.browser.value); });
    els["use-uc"].addEventListener("change", function () { sendField("use_uc", els["use-uc"].checked); });
    els["no-record-text"].addEventListener("change", function () {
      sendField("no_record_text", els["no-record-text"].checked);
    });
    els["manual-submit"].addEventListener("change", function () {
      sendField("manual_submit", els["manual-submit"].checked);
    });
    els["quota"].addEventListener("change", function () {
      sendField("quota", els["quota"].checked);
    });
    els["fallback-locate"].addEventListener("change", function () {
      sendField("fallback_locate", els["fallback-locate"].checked);
    });

    els["count-minus"].addEventListener("click", function () { bumpCount(-1); });
    els["count-plus"].addEventListener("click", function () { bumpCount(1); });

    els["btn-detect"].addEventListener("click", function () {
      showNote("");
      clearTimeout(fieldTimers.url);
      sendField("url", els.url.value);
      edits.then(function () { return api("/api/detect", {}); }).then(function (r) { render(r.state); }).catch(fail);
    });
    els["btn-run"].addEventListener("click", function () {
      showNote("");
      clearTimeout(fieldTimers.url);
      var url = els.url.value;
      edits.then(function () {
        return api("/api/field", {name:"url", value:url});
      }).then(function () { return api("/api/run", {}); }).then(function (r) { render(r.state); }).catch(fail);
    });
    els["btn-stop"].addEventListener("click", function () {
      api("/api/stop", {}).then(function (r) { render(r.state); }).catch(fail);
    });
    els["btn-save-default"].addEventListener("click", function () {
      edits.then(function () { return api("/api/config/save-default", {}); }).then(function (r) { render(r.state); }).catch(fail);
    });
    els["btn-export"].addEventListener("click", function () {
      edits.then(function () {
        return fetch("/api/config/export", {method:"POST", headers:{"Content-Type":"application/json"},
          body:JSON.stringify({name:"weight_config"})});
      })
        .then(function (resp) {
          if (!resp.ok) { return resp.text().then(function (t) { throw new Error(t); }); }
          return resp.blob();
        })
        .then(function (blob) { download(blob, "weight_config.json"); })
        .catch(fail);
    });
    els["file-import"].addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) { return; }
      var reader = new FileReader();
      reader.onload = function () {
        api("/api/config/import", { name: file.name, content: String(reader.result) })
          .then(function (r) { render(r.state); showNote(""); })
          .catch(fail);
      };
      reader.readAsText(file, "utf-8");
      ev.target.value = "";
    });
    els["file-qr"].addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) { return; }
      var reader = new FileReader();
      reader.onload = function () {
        var data = String(reader.result);
        var comma = data.indexOf(",");
        // dataURL 的前缀在这里就剥掉：8MB 的请求体上限是按整条请求算的，
        // 一张手机拍的二维码本来就不小。
        api("/api/qr", {
          filename: file.name,
          image_base64: comma >= 0 ? data.slice(comma + 1) : data
        })
          .then(function (r) { render(r.state); showNote(""); })
          .catch(fail);
      };
      reader.readAsDataURL(file);
      ev.target.value = "";
    });
    document.addEventListener("keydown", function (ev) {
      if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
        // 确认框开着的时候不再叠一次"开始运行"：模态框挡住了鼠标，但挡不住
        // document 上的键盘监听，快捷键照样会发第二个请求、问第二个确认
        if (els["confirm-dialog"].open) { return; }
        els["btn-run"].click();
      }
    });

    els["tab-run"].addEventListener("click", function () { switchView("run"); });
    els["tab-history"].addEventListener("click", function () { switchView("history"); });
    els["btn-hist-refresh"].addEventListener("click", function () {
      setPurgeNote("", "");
      // 走 /api/history/refresh 而不是 /api/state：换视图只想看最新批次，
      // 没必要让浏览器再传一遍整张权重表
      api("/api/history/refresh", {}).then(function (r) {
        paintRuns(r);
        els["answers-body"].textContent = "";
        els["ans-meta"].textContent = "";
        els["answers-empty"].hidden = false;
      }).catch(function (err) {
        setPurgeNote("刷新失败：" + (err.message || err), "fail");
      });
    });
    els["btn-export-runs"].addEventListener("click", function () { downloadCsv("runs"); });
    els["btn-export-answers"].addEventListener("click", function () { downloadCsv("answers"); });
    els["btn-purge"].addEventListener("click", askPurge);
    els["btn-purge-yes"].addEventListener("click", confirmPurge);
    els["btn-purge-no"].addEventListener("click", function () {
      hidePurgeAsk();
      setPurgeNote("已取消，什么都没删。", "");
    });

    els["confirm-yes"].addEventListener("click", function () { answerConfirm(true); });
    els["confirm-no"].addEventListener("click", function () { answerConfirm(false); });
    // Esc / 点遮罩关闭都算"取消"——与桌面版 messagebox 关掉即否同一个语义
    els["confirm-dialog"].addEventListener("cancel", function (ev) {
      ev.preventDefault();
      answerConfirm(false);
    });
  }

  function bumpCount(delta) {
    var next = Math.min(9999, Math.max(1, (parseInt(els.count.value, 10) || 1) + delta));
    els.count.value = String(next);
    sendField("count", next);
  }

  function download(blob, filename) {
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  document.addEventListener("DOMContentLoaded", function () {
    cacheElements();
    bindActions();
    setConn("ok");
    refresh();
    openStream();
  });
})();
