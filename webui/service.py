"""``webui`` 的命令层 —— 由已退役的 ``gui/controller.py``（Tk 宿主）的 7 个命令改写而来。

设计稿：``docs/design/DESIGN_webui.md`` §3。Tk 宿主 v4.0 已整树删除，下文提到它的
地方都是**当时的设计依据**，不是现存对照物。

与 Tk 宿主的三处结构性差异，都是"宿主不同"而非"行为不同"：

  - ``host.root.after(0, fn)`` → 直接 ``session.emit(...)``。webui 没有"主线程亲和性"
    这回事，worker 写完队列就走，所以 Tk 里那串"控件已销毁就静默吞掉"的
    ``except Exception: pass`` 在这里根本不会出现。
  - 按钮 ``configure(state="disabled")`` → ``session.begin_command/end_command`` 的 busy 集合。
  - ``popup_warning("请先填写问卷 URL")`` → 抛 ``ValidationError``，由 api 层翻成 400。
    弹窗是模态阻塞，HTTP 里没有对应物，也不该有。

外部依赖全部从构造函数注入（``create_driver`` / ``detect_questions`` / ``decode_qr`` /
``spawn`` / ``build_config`` …），默认值才是真实现 —— Tk 那份是模块级 try 导入 +
运行时判空，测的时候只能 monkeypatch 全局，这里不用。

**``_QUESTION_COUNT_JS`` 与 ``_TYPE_LABELS`` 刻意复制一份而不是共享**：迁移时 Tk
是参照实现，共用常量等于让对拍提前失去独立性（设计稿 §10 步骤 4 的教训）。
Tk 删除后两份仍各自维护——webui 这份有 ``_TYPE_LABELS`` 的契约测试盯着。
"""

from __future__ import annotations

import copy
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable
from typing import Any

from src.config_io import apply_weight_config
from src.history_export import EXPORTS, build
from src.models import RunState, attempt_budget, normalize_question_type
from src.weight_text import parse_weight_texts
from webui.session import RunSession, ValidationError

logger = logging.getLogger("wjx.webui.service")

#: 「清理 N 天前」的 N。与 CLI 侧 ``purge_old`` 的默认口径同一个数，
#: 两个界面按同一个期限删数据才谈得上"同一份历史库"。
PURGE_DAYS = 7

#: 批次列表一次最多取多少条：SQLite 本地读，500 条也就几毫秒，
#: 但界面拿不到分页控件之前不该无上限地拉（长跑 9999 份的库会有几万行）。
HISTORY_MAX_LIMIT = 500

#: 历史页默认一次给多少批：够看一整屏，又不至于把 9999 份的库全拉进浏览器
HISTORY_PAGE = 50


def _clamp_limit(limit: int) -> int:
    return max(1, min(int(limit), HISTORY_MAX_LIMIT))

try:  # selenium 是可选的：缺了只是探测/扫码不可用，配置与历史照常
    from selenium.webdriver.support.ui import WebDriverWait

    from src.browser import create_driver as _create_driver
    from src.detection import detect_questions as _detect_questions
    from src.verification import (
        is_smart_verification_showing as _is_smart_verification_showing,
        wait_for_manual_verification as _wait_for_manual_verification,
    )

    SELENIUM_AVAILABLE = True
except Exception:  # pragma: no cover - 无 selenium 的环境
    WebDriverWait = None
    _create_driver = None
    _detect_questions = None
    _is_smart_verification_showing = None
    _wait_for_manual_verification = None
    SELENIUM_AVAILABLE = False

try:
    from src.qr_utils import decode_qr_from_image as _decode_qr
except Exception:  # pragma: no cover
    _decode_qr = None

try:
    from src.history import SubmissionHistory as _SubmissionHistory
except Exception:  # pragma: no cover
    _SubmissionHistory = None

_ROUND_LEVELS: dict[str, str] = {
    "success": "OK",
    "failed": "FAIL",
    "unknown": "FAIL",
    "error": "FAIL",
    "browser_dead": "WARN",
    "aborted": "WARN",
}

#: 全量读明细的行数上限（与 src.reliability 的扫描上限同一口径：
#: 100 份 × 60 题级别的批次必须在明细页与导出里完整 —— query_answers 默认 5000
#: 是静默截断，缺行无提示）
_ANSWER_SCAN_LIMIT = 1_000_000

_QUESTION_COUNT_JS: str = (
    "return ("
    "document.querySelectorAll('input[type=\"radio\"], input[type=\"checkbox\"]').length"
    " + document.querySelectorAll('input[type=\"text\"], textarea').length"
    " + document.querySelectorAll('select').length"
    " + document.querySelectorAll('div.ui-slider, div.star, div.question-rating, div.scale-span').length"
    " + document.querySelectorAll('div.field div.label').length"
    ");"
)

_TYPE_LABELS: dict[str, str] = {
    "single": "单选",
    "multi": "多选",
    "dropdown": "下拉",
    "scale": "量表",
    "text": "填空",
    "matrix": "矩阵",
    "matrix_multi": "矩多",
    "matrix_scale": "矩量",
    "sort": "排序",
}
# v4.2：与 webui/weights.TYPE_LABELS 对拍（后者 36 行有 matrix_scale，这里此前漏了，
# 探测汇总不统计"矩量"题）—— 两个副本必须同步，或将来合并成单一真相。

READY_STATUS = "就绪"
DETECT_STATUS = "正在探测题目..."
QR_STATUS = "正在解析二维码..."


def _spawn_thread(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


def _relative_to(path: str, root: str) -> str:
    """日志里报相对路径；跨盘符时 ``relpath`` 会抛 ValueError，退回绝对路径。

    Tk 那份没有这层保护：导出**已经成功**之后因为一句日志把整条命令报成 FAIL。
    """
    try:
        return os.path.relpath(path, root)
    except ValueError:
        return path


def compatible_entry(question: dict, entry: dict) -> bool:
    if normalize_question_type(question.get("type")) != normalize_question_type(entry.get("type")):
        return False
    choices = question.get("choices")
    if choices and entry.get("weights") and len(choices) != len(entry["weights"]):
        return False
    return not entry.get("choice_labels") or entry["choice_labels"] == question.get("choice_labels")


class WebService:
    """探测 / 扫码 / 配置三件套 / 探测回调。运行循环在步骤 3 之后另说。"""

    def __init__(
        self,
        session: RunSession,
        *,
        save_weight_config: Callable[..., object] | None = None,
        load_weight_config: Callable[..., Any] | None = None,
        validate_weight_config: Callable[[dict], list[str]] | None = None,
        build_config: Callable[[], dict] | None = None,
        create_driver: Callable[..., Any] | None = _create_driver,
        detect_questions: Callable[[Any], list[dict]] | None = _detect_questions,
        is_smart_verification_showing: Callable[[Any], bool] | None = (
            _is_smart_verification_showing
        ),
        wait_for_manual_verification: Callable[[Any], bool] | None = (
            _wait_for_manual_verification
        ),
        decode_qr: Callable[[str], str | None] | None = _decode_qr,
        spawn: Callable[[Callable[[], None]], None] = _spawn_thread,
        history_db_cls: Any | None = _SubmissionHistory,
        # 默认走 SSE 反向通道（浏览器里答）；测试与别的宿主可以整个换掉
        confirm: Callable[[str, str], bool | str] | None = None,
        run_batch_fn: Callable[..., None] | None = None,
        join_timeout: float = 30.0,
        page_ready_timeout: int = 25,
        question_ready_timeout: int = 15,
        settle_seconds: float = 2.0,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.session = session
        self._save_wc = save_weight_config
        self._load_wc = load_weight_config
        self._validate_wc = validate_weight_config
        self._build_cfg = build_config
        self._create_driver = create_driver
        self._detect_questions = detect_questions
        self._verification_showing = is_smart_verification_showing
        self._wait_verification = wait_for_manual_verification
        self._decode_qr = decode_qr
        self._spawn = spawn
        self._page_ready_timeout = page_ready_timeout
        self._question_ready_timeout = question_ready_timeout
        self._settle_seconds = settle_seconds
        self._sleep = sleeper
        self._history_db_cls = history_db_cls
        self._confirm = confirm if confirm is not None else session.confirms.ask
        self._run_batch = run_batch_fn
        self._join_timeout = join_timeout
        self._db_cached: Any = None
        self._db_init_lock = threading.Lock()   # get_db 懒构造的初始化锁（v4.1）
        self._state: RunState | None = None
        self._run_thread: threading.Thread | None = None
        # 「清理历史」的一次性凭据：预览发一张、确认用掉一张（见 purge_preview）
        self._purge_lock = threading.Lock()
        self._purge_token: str | None = None
        # v4.2 全面审查 P1-2：start_run 的「检查 running → 占用运行状态」两步之间
        # 夹着配置处理、状态创建、续传确认与数据库操作，多线程 Web 服务下两个并发
        # 请求可以同时穿过检查、各自启动一个批次执行器。此锁把"进入启动流程"变成
        # 原子动作：非阻塞 acquire，抢不到说明另一次启动正在准备中，直接拒绝。
        self._start_lock = threading.Lock()
        # v4.2 全面审查 P1-4：最近一次导入的**完整结构化配置**。表格文本只承载
        # weights / row_weights / order / options 这些列里表达得了的字段，
        # count_options / count_weights / pick_* / dimension 等高级字段必须留在
        # 这份结构里，启动重建时合并回去（见 build_weight_config）。
        self._imported_struct: dict[int, dict] | None = None
        self._bound: dict[int, dict] = {}

    # ------------------------------------------------------------ 内部

    def _log(self, msg: str, tag: str = "INFO") -> None:
        self.session.log(msg, tag)

    def _save_ready(self, action: str) -> Callable[..., object] | None:
        """导出类动作的前置检查：能救就返回那个导出函数，不能就报过原因并给 None。

        返回**函数本身**而不是 bool：调用方拿到的是同一个被验过的对象，
        于是"检查说可以、调用时又是 None"这种错位在结构上不存在，
        也不用在调用点挂一条 ``# type: ignore``。
        """
        if not self.session.availability.config_io or self._save_wc is None:
            self._log(f"未加载 src/config_io，无法{action}配置", "FAIL")
            return None
        return self._save_wc

    def current_config_for_export(self) -> dict | None:
        """给 api 层用的公开入口：拿当前权重表对应的 cfg，拿不到就返回 None。"""
        return self._current_config()

    def _current_config(self) -> dict | None:
        cfg = self.build_weight_config() if self._build_cfg is None else self._build_cfg()
        if not cfg:
            self._log("当前没有可导出的权重配置（请先探测题目）", "WARN")
            return None
        return cfg

    # ------------------------------------------------------------ 配置 IO

    def export_config(self, filepath: str) -> None:
        save = self._save_ready("导出")
        if save is None:
            return
        cfg = self._current_config()
        if cfg is None:
            return
        try:
            meta = {
                "name": os.path.splitext(os.path.basename(filepath))[0],
                "description": f"Web 界面导出 · 共 {len(cfg)} 道题",
                "survey_url": self.session.url[:200],
            }
            warnings = self._validate_wc(cfg) if self._validate_wc else []
            if warnings:
                self._log(
                    f"导出前校验发现 {len(warnings)} 条警告，首条：{warnings[0]}", "WARN"
                )
            save(filepath, cfg, meta=meta)
            self._log(
                f"✓ 已导出配置 → {_relative_to(filepath, self.session.paths.user_data_root)}",
                "OK",
            )
        except Exception as e:
            self._log(f"导出配置失败: {type(e).__name__}: {e}", "FAIL")

    def save_default_config(self) -> None:
        save = self._save_ready("另存默认")
        if save is None:
            return
        cfg = self._current_config()
        if cfg is None:
            return
        path = self.session.paths.default_config_path
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            meta = {
                "name": "default_weight_config",
                "description": f"Web 界面另存默认 · 共 {len(cfg)} 道题",
                "survey_url": self.session.url[:200],
            }
            save(path, cfg, meta=meta)
            self._log(f"✓ 已另存默认配置 → {_relative_to(path, self.session.paths.user_data_root)}",
                      "OK")
        except Exception as e:
            self._log(f"另存默认配置失败: {type(e).__name__}: {e}", "FAIL")

    def import_config(self, path: str, *, allow_clear: bool = False) -> None:
        # v4.2 全面审查 P1-3：导入会整体替换全局 WEIGHT_CONFIG，运行中的批次若还
        # 在读全局，一批答案就会混用两份配置。服务端必须自己拦 —— 只禁界面按钮
        # 挡不住直接打 API 的请求。（批次本身已改为读启动时的快照，这是第二道防线；
        # 这里拒绝的是"导入成功"的假象与后续批次被静默换配置。）
        if self.session.running:
            raise ValidationError(
                "批次运行中不能导入配置（会改变运行规则与统计口径）；请先停止运行")
        if self._start_lock.locked():
            raise ValidationError("启动确认中，不能更换配置")
        if not (self.session.availability.config_io and self._load_wc is not None):
            raise ValidationError("未加载 src/config_io，无法导入配置")
        if not os.path.exists(path):
            raise ValidationError("配置文件不存在")
        try:
            cfg, meta = self._load_wc(path)
        except Exception as e:
            raise ValidationError(f"读取配置失败，原设置未动。{e}") from e
        if not cfg and not allow_clear and (self.session.weight_texts or self._imported_struct):
            raise ValidationError("空模板将清除当前配置，请先确认清空")

        problems = self._validate_wc(cfg) if self._validate_wc else []
        if problems:
            # 与 CLI --config 同一结论：validate_weight_config 返回的列表里全部是
            # 错误级条目（结构非法 / 全零权重 / NaN / 长度不匹配 —— 都会破坏运行时），
            # 没有纯劝告类。CLI 对同一份配置硬退 2，这里此前却逐条 WARN 后照常载入
            # —— 两个入口对同一份坏配置结论相反。拒绝且不动现有配置；启动期的
            # auto_load_default_config 自有 try/except，不会因此起不来。
            for p in problems[:10]:
                self._log(f"[校验拒绝] {p}", "FAIL")
            raise ValidationError(
                f"配置校验未通过（{len(problems)} 项），已拒绝载入 —— "
                "现有配置未动；修正 JSON 后重新导入")
        self._log("配置载入 · 校验通过", "INFO")

        # v4.2 全面审查 P1-4：把校验通过的完整结构化配置留在手边 —— 表格文本
        # 承载不了 count_options / count_weights / pick_* / dimension 等高级字段，
        # 启动重建（build_weight_config）时按题号合并回去。下一次导入整体顶掉。
        self._imported_struct = copy.deepcopy(cfg)

        # 整体替换语义（与 CLI --config 同一份实现）：合并会让上一份配置里
        # 本份没有的题号静默残留，于是"载入配置"的结果取决于你之前载入过什么。
        apply_weight_config(cfg, replace=True)
        synced = self._bind_preset(cfg)
        meta_name = meta.get("name") or os.path.basename(path)
        self._log(
            f"✓ 已载入「{meta_name}」· 配置 {len(cfg)} 道 · 同步到表格 {synced} 道",
            "OK",
        )
        self.session.emit_state()

    def auto_load_default_config(self) -> None:
        path = self.session.paths.default_config_path
        if not (os.path.exists(path) and self.session.availability.config_io):
            return
        try:
            self.import_config(path)
        except Exception as e:  # 启动期任何失败都只降级，不拦启动
            self._log(f"[启动] 自动载入默认配置跳过: {type(e).__name__}: {e}",
                      "FAIL" if isinstance(e, ValidationError) else "WARN")

    # ------------------------------------------------------------ 二维码

    def import_qr(self, filepath: str) -> None:
        if self._decode_qr is None:
            self._log("二维码模块未加载，无法导入", "FAIL")
            return
        # 与 detect_questions 同一条守卫：begin_command 只做标记不拦人，两次快速
        # 导入会并发解码、并发 set_field("url")，谁后到谁说了算 —— 拦一下。
        if self.session.is_busy("qr"):
            self._log("上一张二维码还在解析，忽略这次导入", "WARN")
            return
        self.session.begin_command("qr")
        self.session.set_status(QR_STATUS)
        self._log(f"正在解析二维码: {os.path.basename(filepath)}", "INFO")
        try:
            result = self._decode_qr(filepath)
        except Exception as e:
            self._log(f"二维码解析失败: {type(e).__name__}: {e}", "FAIL")
            result = None
        if result:
            try:
                self.session.set_field("url", result)
            except ValidationError as e:
                self._log(f"二维码解出的内容不是合法 URL: {e}", "FAIL")
            else:
                self._log(f"二维码解析成功 ✓: {result}", "OK")
        else:
            self._log("未识别到二维码内容 ✗", "FAIL")
        self.session.restore_idle_status(READY_STATUS)
        self.session.end_command("qr")

    # ------------------------------------------------------------ 探测题目

    def detect_questions(self) -> None:
        if self._create_driver is None or self._detect_questions is None:
            self._log("探测模块未加载，请检查 src 导入", "FAIL")
            return
        url = self.session.url.strip()
        if not url:
            raise ValidationError("请先填写问卷 URL")
        if self.session.is_busy("detect"):
            return
        self.session.begin_command("detect")
        self.session.set_status(DETECT_STATUS)
        self._log("正在连接问卷页面，探测题目结构...", "HEADER")
        revision = self.session.url_revision
        self._spawn(lambda: self._detect_worker(url, revision))

    def _detect_worker(self, url: str, revision: int | None = None) -> None:
        driver = None
        try:
            create = self._create_driver
            detect = self._detect_questions
            if create is None or detect is None:  # pragma: no cover - 只为类型收窄
                return
            driver = create(self.session.browser, use_uc=bool(self.session.use_uc))
            driver.get(url)
            self._wait_page_ready(driver)
            self._sleep(self._settle_seconds)
            if not self._pass_verification(driver):
                return
            if not self._locate_question_area(driver):
                return
            if detect is _detect_questions:
                from src.detection import inspect_loaded_questions
                questions = inspect_loaded_questions(driver)
            else:
                questions = detect(driver)
            driver.switch_to.default_content()
            if not questions:
                self._log("未探测到任何题目", "FAIL")
                return
            if self.session.url.strip() != url or (revision is not None and revision != self.session.url_revision):
                self._log("问卷已切换，忽略上一个地址的探测结果", "WARN")
                return
            self.on_questions_detected(questions)
        except Exception as e:
            self._log(f"探测失败: {type(e).__name__}: {e}", "FAIL")
        finally:
            if driver is not None:
                try:
                    driver.quit()
                except Exception:
                    logger.debug("探测收尾 driver.quit() 失败（忽略）", exc_info=True)
            self.session.restore_idle_status(READY_STATUS)
            self.session.end_command("detect")

    def _wait_page_ready(self, driver: Any) -> None:
        if WebDriverWait is None:
            return
        try:
            WebDriverWait(driver, self._page_ready_timeout).until(
                lambda d: d.execute_script("return document.readyState") == "complete"
            )
        except Exception:
            logger.debug("探测页 readyState 等待未完成（继续探测）", exc_info=True)

    def _pass_verification(self, driver: Any) -> bool:
        if self._verification_showing is None or not self._verification_showing(driver):
            return True
        self._log("检测到验证码，请在浏览器中手动完成...", "WARN")
        if self._wait_verification is None:
            return True
        if self._wait_verification(driver):
            return True
        self._log("验证超时，探测失败", "FAIL")
        return False

    def _locate_question_area(self, driver: Any) -> bool:
        """题目可能不在主文档里 —— 逐 iframe 找一遍，与 Tk 宿主同一套做法。"""
        if driver.execute_script(_QUESTION_COUNT_JS):
            return True
        frames = driver.execute_script("return document.querySelectorAll('iframe').length")
        for i in range(frames):
            driver.switch_to.frame(i)
            if driver.execute_script(_QUESTION_COUNT_JS):
                return True
            driver.switch_to.default_content()
        driver.switch_to.default_content()
        self._log("未能在页面中找到题目元素", "FAIL")
        return False

    def on_questions_detected(self, questions: list[dict]) -> None:
        sess = self.session
        if sess.questions and sess.questions != questions and not sess.pending_config:
            # Rebind only actual edits. A default row is not a user preset.
            from webui.weights import default_text_for
            previous = self.build_weight_config()
            edited = {q["q"] for q in sess.questions
                      if sess.weight_texts.get(q["q"]) != default_text_for(q)}
            self._imported_struct = {i: v for i, v in previous.items()
                                     if i in edited or i in self._bound}
        identical = sess.questions == questions
        sess.set_questions(questions)
        if not identical:
            self._bind_preset(self._imported_struct or {})
        counts: dict[str, int] = {}
        for q in questions:
            bucket = _TYPE_LABELS.get(normalize_question_type(q.get("type")))
            if bucket:
                counts[bucket] = counts.get(bucket, 0) + 1
        summary = "、".join(f"{v} {k}" for k, v in counts.items()) or "未识别题型"
        self._log(f"探测完成，共 {len(questions)} 题（{summary}）", "OK")
        for q in questions:
            if q.get("conditional"):
                reason = q.get("branch_reason") or "条件分支未确定"
                self._log(f"Q{q['q']} {reason}，请核对后重新探测", "WARN")
        if sess.pending_config:
            self._log(f"待确认的配置题号 {sess.pending_config}，当前不能启动", "WARN")
        self._log("请在表格中调整权重后点击「开始运行」", "INFO")


    # ------------------------------------------------------------ 历史库

    def get_db(self) -> Any | None:
        """进程内唯一的 ``SubmissionHistory``（懒构造 + 缓存 + 初始化锁）。

        理由与它当初在桌面版里成立过的同一条：每个实例构造都要跑一遍含全表
        去重扫描的迁移，句柄不关就泄漏，而库里那把"串行化所有 DB 操作"的锁跨不了连接。
        v4.1：构造本身也要进锁 —— 此前两个请求线程同时首调（如 /api/history/runs
        与 /api/history/purge 同刻到达）会各建一个实例，后写的引用覆盖先写的，
        先那个连接没人 close，且两把库内锁互不知晓，"串行化"成了空话。
        """
        if self._db_cached is not None:
            return self._db_cached
        with self._db_init_lock:
            if self._db_cached is not None:          # 双重检查：等锁期间别人已建好
                return self._db_cached
            if not self.session.availability.history or self._history_db_cls is None:
                return None
            path = self.session.paths.history_db_path
            try:
                dirname = os.path.dirname(path)
                if dirname and not os.path.exists(dirname):
                    os.makedirs(dirname, exist_ok=True)
                self._db_cached = self._history_db_cls(path)
                return self._db_cached
            except Exception as e:
                self._log(f"历史记录数据库打开失败: {type(e).__name__}: {e}", "WARN")
                return None

    def close_db(self) -> None:
        db, self._db_cached = self._db_cached, None
        if db is None:
            return
        try:
            db.close()
        except Exception as e:
            self._log(f"关闭历史库失败: {type(e).__name__}: {e}", "WARN")

    # ------------------------------------------------------------ 历史记录

    def history_runs(self, limit: int = 50) -> list[dict]:
        """批次列表（最新在前）。库打不开时给空表而不是报错 —— 界面照样能用。"""
        db = self.get_db()
        if db is None:
            return []
        try:
            return [dict(r) for r in db.query_runs(limit=_clamp_limit(limit))]
        except Exception as e:
            self._log(f"读批次列表失败: {type(e).__name__}: {e}", "FAIL")
            return []

    def history_stats(self) -> dict:
        db = self.get_db()
        if db is None:
            return {}
        try:
            return dict(db.stats_summary())
        except Exception as e:
            self._log(f"读全库统计失败: {type(e).__name__}: {e}", "FAIL")
            return {}

    def review_replay(self, run_id: int, attempt: int, source_row: int, decision: str) -> None:
        if self.session.running or self._start_lock.locked():
            raise ValidationError("请先等待当前批次停止")
        db = self.get_db()
        if db is None:
            raise ValidationError("历史库未打开")
        try:
            db.review_replay(run_id, attempt, source_row, decision)
        except ValueError as e:
            raise ValidationError(str(e)) from e

    def history_summary(self, run_id: int) -> dict:
        db = self.get_db()
        return db.attempt_summary(run_id) if db and hasattr(db, "attempt_summary") else {}

    def history_answers(self, run_id: int, success_only: bool = False) -> list[dict]:
        db = self.get_db()
        if db is None:
            return []
        try:
            # v4.2：显式放大 limit —— query_answers 默认 5000 行静默截断，
            # 大批次（100 份 × 60 题）的明细页/导出会缺行且无提示
            return [dict(a) for a in
                    db.query_answers(int(run_id), limit=_ANSWER_SCAN_LIMIT,
                                     **({"success_only": True} if success_only else {}))]
        except Exception as e:
            self._log(f"读第 {run_id} 批明细失败: {type(e).__name__}: {e}", "FAIL")
            return []

    def history_export(self, kind: str, *, run_id: int | None = None,
                       success_only: bool = False) -> tuple[str, bytes]:
        """``kind`` → ``(文件名, CSV 字节)``。格式与桌面版共用 ``src.history_export``。

        utf-8-sig（BOM）是"Excel 双击要认得出中文"那条针对文件的决定，桌面版这么做，
        下载这边也必须这么做 —— 少一个 BOM，Excel 打开就是一屏乱码。
        """
        if kind not in EXPORTS:
            raise ValidationError(f"未知的导出类型：{kind!r}")
        db = self.get_db()
        if db is None:
            raise ValidationError("未加载 src.history，无法导出历史记录")
        try:
            if kind == "answers":
                # 两条整库查询（history.export_runs / export_answers，均无 LIMIT），
                # 按 runs 的既有顺序分组合并 —— 此前写死 limit=10000（老库导出静默
                # 缺行），且按 runs 逐批 query_answers 是 N+1（万级批次 = 万次查询）。
                # 单条查询后"某一批明细读不动"这个失败模式不复存在：读不动就是整份
                # 导出失败、走下面的统一报错 —— 那比静默缺行诚实。
                by_run: dict[int, list[dict]] = {}
                answers = (db.export_answers(run_id=run_id, success_only=success_only)
                           if run_id is not None or success_only else db.export_answers())
                for a in answers:
                    by_run.setdefault(int(a["run_id"]), []).append(dict(a))
                rows: list[dict] = []
                for run in [dict(r) for r in db.export_runs()]:
                    rows.extend(by_run.pop(int(run["id"]), []))
            else:
                rows = [dict(r) for r in db.export_runs() if run_id is None or r["id"] == run_id]
        except Exception as e:
            self._log(f"导出历史记录失败: {type(e).__name__}: {e}", "FAIL")
            raise ValidationError(f"导出失败：{type(e).__name__}: {e}") from e
        _name, text = build(kind, rows)
        return _name, text.encode("utf-8-sig")

    def purge_preview(self) -> dict:
        """不删任何东西，只报"会删几条"并发一张一次性凭据。

        桌面版靠 ``messagebox`` 确认；Web 这边把确认做成**服务端发、客户端回**的
        token：数字由服务端算、删除由服务端做，请求里没有任何"删多少"可以被改。
        """
        db = self.get_db()
        if db is None:
            raise ValidationError("未加载 src.history，无法清理历史记录")
        try:
            count = db.count_runs_older_than(PURGE_DAYS)
        except Exception as e:
            self._log(f"预览清理范围失败: {type(e).__name__}: {e}", "FAIL")
            raise ValidationError(f"预览失败：{type(e).__name__}: {e}") from e
        token = secrets.token_urlsafe(16)
        with self._purge_lock:
            self._purge_token = token
        return {"days": PURGE_DAYS, "count": count, "token": token}

    def purge_confirm(self, token: Any) -> int:
        """凭 token 才真删；**一次性的** —— 用掉就作废，新预览顶掉旧 token。

        重放同一个 token 会二次删除，而第二次删的是"这之后又满 7 天"的那批数据，
        症状是很久以后才发现少记录。

        token 不对时**不动**当前待确认的那张：服务只监听回环、token 是 128 位随机数，
        这里要挡的不是爆破而是"两个标签页各预览了一次"—— 把对的凭据连带作废，
        用户只会觉得点了没反应。
        """
        db = self.get_db()
        if db is None:
            raise ValidationError("未加载 src.history，无法清理历史记录")
        with self._purge_lock:
            if not token or token != self._purge_token:
                raise ValidationError("确认凭据无效或已用过，请重新点一次「清理」")
            self._purge_token = None
        try:
            removed = int(db.purge_old(days_older_than=PURGE_DAYS))
        except Exception as e:
            self._log(f"清理旧历史失败: {type(e).__name__}: {e}", "FAIL")
            raise ValidationError(f"清理失败：{type(e).__name__}: {e}") from e
        self._log(f"已清理 {removed} 条 {PURGE_DAYS} 天前的运行记录", "OK")
        return removed

    # ------------------------------------------------------------ 权重表

    def _resolve_preset(self, cfg: dict[int, dict]) -> tuple[dict, dict[int, str], dict, dict]:
        """Always resolve against the original identity, never the edited row number."""
        from src.anchoring import normalize_title, question_signature
        from webui.weights import default_text_for

        sess = self.session
        known = {int(q["q"]): q for q in sess.questions}
        bound: dict[int, dict] = {}
        pending: dict[int, str] = {}
        sources: dict[int, str] = {}
        texts = {i: default_text_for(q) for i, q in known.items()}
        for old, entry in cfg.items():
            anchor = entry.get("anchor") or {}
            candidates = [old] if old in known else []
            if anchor:
                title = normalize_title(anchor.get("title"))
                candidates = [
                    i for i, q in known.items()
                    if title and title == normalize_title(q.get("title"))
                ]
            i = candidates[0] if len(candidates) == 1 else None
            reason = ""
            if not known:
                reason = "尚未探测"
            elif not candidates:
                reason = "已加载题目中未找到，请检查分页或题干"
            elif i is None or i in bound:
                reason = "题干重复或同一题被多条配置引用"
            elif (anchor.get("signature") and anchor["signature"] != question_signature(known[i])
                  or not compatible_entry(known[i], entry)):
                reason = "题型、规模或选项顺序变化"
            elif known[i].get("conditional"):
                reason = known[i].get("branch_reason") or "条件分支待确认"
            if reason or i is None:
                pending[old] = reason
                if old not in known:
                    texts[old] = format_weights_for_entry(entry)
                continue
            bound[i] = copy.deepcopy(entry)
            sources[i] = f"预设 Q{old}" if anchor else "预设（仅按题号）"
            texts[i] = format_weights_for_entry(entry)
        return bound, pending, sources, texts

    def _bind_preset(self, cfg: dict[int, dict]) -> int:
        sess = self.session
        bound, pending, sources, texts = self._resolve_preset(cfg)
        self._bound = bound
        sess.pending_config = list(pending)
        sess.pending_reasons = pending
        sess.sources = sources
        sess.weight_texts.clear()
        sess.set_weight_texts(texts)
        return len(bound)

    def build_weight_config(self) -> dict:
        sess = self.session
        if not sess.questions:
            return copy.deepcopy(self._imported_struct or {})
        if sess.pending_config:
            raise ValidationError("预设未唯一匹配或结构变化，请核对后重新导入，或清除预设。"
                                  + " ".join(f"Q{i} {msg}" for i, msg in sess.pending_reasons.items()))
        unchanged = {i: v for i, v in self._bound.items()
                     if sess.weight_texts.get(i) == format_weights_for_entry(v)}
        questions = [q for q in sess.questions if q["q"] not in unchanged]
        parsed, warnings = parse_weight_texts(questions, sess.weight_texts)
        if warnings:
            for warning in warnings:
                self._log(warning, "WARN")
            raise ValidationError("请修正权重输入。" + " ".join(warnings[:3]))
        merged = _merge_imported_advanced(self._bound, parsed, {q["q"] for q in questions})
        for q in sess.questions:
            entry = merged.get(q["q"])
            if entry is not None and q.get("choice_labels"):
                entry["choice_labels"] = q["choice_labels"]
        errors = self._validate_wc(merged) if self._validate_wc else []
        if errors:
            raise ValidationError("配置无效。" + " ".join(errors[:3]))
        return merged

    # ------------------------------------------------------------ 运行循环

    def start_run(self) -> None:
        """与 Tk 的 ``_on_start`` 同序：校验 → 落权重 → 建 RunState → 问续传 → 起线程。

        ``RunState`` 建好之后 worker 再也不读界面状态，所以跨线程读 UI 这件事
        在这里就断掉了 —— 这是整套 GUI 编排里最容易出事的一步。

        v4.2 全面审查 P1-2：Web 服务是多线程的，"检查 running" 与 "占用运行状态"
        之间夹着几十毫秒的准备（配置、续传确认、DB），两个并发请求能同时穿过
        检查、各自起一个批次。进入启动流程必须先原子占用 ``_start_lock``：
        非阻塞抢锁，抢不到说明另一次启动正在准备中 —— 拒绝而不是排队
        （排队只会让第二个批次在第一个结束的瞬间悄悄开跑）。
        """
        if self.session.running:
            return
        if not self._start_lock.acquire(blocking=False):
            self._log("上一次启动还在准备中，本次启动请求已忽略", "WARN")
            return
        try:
            self._start_run_locked()
        finally:
            self._start_lock.release()

    def _start_run_locked(self) -> None:
        """start_run 的本体（文档见 start_run）；并发互斥由 _start_lock 保证。"""
        if self.session.running:
            return
        url = self.session.url.strip()
        if not url:
            raise ValidationError("请先填写问卷 URL")
        total = self.session.count

        if self.session.is_busy("detect"):
            raise ValidationError("题目探测中，请稍后再试")
        cfg = self.build_weight_config() if self.session.questions else {}
        from webui.weights import default_text_for
        unresolved = [q["q"] for q in self.session.questions if q.get("conditional")
                      and (q["q"] in self._bound or
                           self.session.weight_texts.get(q["q"], "") != default_text_for(q))]
        if unresolved:
            raise ValidationError(f"条件题 {unresolved} 待确认，请核对分支后重新探测")
        if self._imported_struct and not self.session.questions:
            raise ValidationError("已载入预设，待匹配。请先探测题目，确认配置后再启动")
        if not cfg:
            self._log("未配置权重表格，普通单选使用等权重随机，其余按题型默认规则", "WARN")

        state = RunState(
            mode="quota" if self.session.quota else "attempts",
            attempts_cap=attempt_budget(total, self.session.quota, self.session.max_attempts),
            total_target=total,
            resume_start_idx=1,
            browser=self.session.browser,
            use_uc=self.session.use_uc,
            survey_url=url[:500],
            no_record_text=self.session.no_record_text,
            manual_submit=self.session.manual_submit,
            weight_config_snapshot=RunState.snapshot_weight_config(
                cfg),
        )
        db = self.get_db()
        if db is None and self.session.availability.history and self._history_db_cls is not None:
            raise ValidationError("历史库无法打开，不能核对上次进度，启动已取消")
        if db is not None and not self._apply_resumable_run(state, url, db):
            return

        apply_weight_config(state.weight_config_snapshot or {}, replace=True)
        self._state = state
        self.session.start_run(state.total_target)
        self._sync_progress()
        self._log("═" * 40, "HEADER")
        if state.resume_start_idx > 1:
            # v4.1：起点是"第几次尝试"（含已烧掉的失败轮），不再与"第几份"混称
            self._log(f"▶ 断点续传启动：从第 {state.resume_start_idx} 次尝试 → "
                      f"共 {state.attempts_cap} 次尝试（目标 {state.total_target} 份）",
                      "HEADER")
        else:
            self._log(f"▶ 开始执行，目标 {state.total_target} 份", "HEADER")
        if state.manual_submit:
            self._log("人工提交 : 每一份都停在提交按钮前，由你核对后自己点"
                      "（超时没人点 = 这一份没交出去，计失败）", "WARN")
        # v4.2 配额调度：启动一刻冻结开关（RunState 建好之后 worker 不再读界面状态），
        # 隐含 target-success —— -n 就是目标成功份数，failed/UNKNOWN 不占配额。
        quota_mode = state.mode == "quota"
        if quota_mode:
            self._log("配额调度 : 单选/下拉恰好按配置比例兑现到成功份数上 —— "
                      f"-n {state.total_target} 即目标成功份数，失败/未知不占配额"
                      "（多选/矩阵/排序/量表维持原语义）", "WARN")
        # v4.4 降级定位：与 quota 同款在启动一刻冻结（worker 不再读界面状态）
        fallback_locate = bool(self.session.fallback_locate)
        if fallback_locate:
            self._log("降级定位 : 主选择器失配时用题干/属性锚点重定位重试"
                      "（平台改版场景，日志里看 [relocate] 行）", "WARN")
        self._log("═" * 40, "HEADER")
        self._run_thread = threading.Thread(target=self._run_loop,
                                            args=(state, quota_mode, fallback_locate),
                                            name="wjx-run", daemon=True)
        self._run_thread.start()

    def request_stop(self) -> None:
        state = self._state
        if state is None or not self.session.running:
            return
        state.request_stop()
        self.session.request_stop()
        self._log("用户请求停止：当前轮次会在下一个题目边界收尾（不再提交该份）",
                  "WARN")

    def wait_for_run(self, timeout: float | None = None) -> bool:
        thread = self._run_thread
        if thread is None:
            return True
        thread.join(timeout if timeout is not None else self._join_timeout)
        return not thread.is_alive()

    def _run_loop(self, state: RunState, quota_mode: bool = False,
                  fallback_locate: bool = False) -> None:
        """批次语义只有一份实现：这里只是把 RunState 交给 ``src.cli.run_batch``。

        与 Tk 宿主共用同一个入口，所以"GUI 与 CLI 跑出不同结果"这类问题
        在结构上不存在。``quota_mode`` 由 start_run 在启动一刻冻结（隐含
        target-success —— -n 就是目标成功份数，见 src/quota.py C1）。
        ``fallback_locate`` 同款冻结（v4.4 降级定位）。
        """
        run_batch = self._run_batch
        if run_batch is None:                                  # pragma: no cover
            from src.cli import run_batch as _run_batch        # 真引擎入口
            run_batch = _run_batch

        def on_round(res) -> None:
            self._log(
                f"[{res.index}/{state.total_target}] {res.message}"
                f"  (✓{state.success_count} ✕{state.fail_count})",
                _ROUND_LEVELS.get(res.outcome, "INFO"),
            )
            self._sync_progress()

        try:
            run_batch(state.survey_url, int(state.total_target),
                      browser=state.browser, use_uc=state.use_uc,
                      history_db=self.get_db(),
                      weight_config=state.weight_config_snapshot,
                      no_record_text=state.no_record_text,
                      manual_submit=state.manual_submit,
                      target_success=quota_mode,
                      quota_mode=quota_mode,
                      fallback_locate=fallback_locate,
                      state=state,
                      on_round=on_round,
                      log=lambda msg: self._log(msg, "INFO"),
                      stop_check=lambda: state.stop_flag,
                      error_suffix=f"Web · browser={state.browser} "
                                   f"uc={state.use_uc}")
        except Exception as e:
            self._log(f"运行异常: {type(e).__name__}: {e}", "FAIL")
        except KeyboardInterrupt:
            # v4.2：run_batch 不再吞 Ctrl+C（CLI 侧要非零退码）。Web 宿主的 worker
            # 线程收不到真实 SIGINT，这只是防御 —— 收到时当一次正常收尾。
            self._log("批次被中断（Ctrl+C）", "WARN")
        finally:
            self._finish_run()

    def _sync_progress(self) -> None:
        state = self._state
        if state is None:
            return
        current = (max(1, state.resume_start_idx) if state.current_attempt <= 0
                   else state.displayed_round)
        self.session.attempt_count = state.success_count + state.fail_count
        self.session.attempt_limit = state.resume_start_idx - 1 + state.attempts_cap
        self.session.unknown_count = state.unknown_count
        if state.mode == "quota":
            current = state.success_count
        self.session.update_progress(success=state.success_count,
                                     fail=state.fail_count,
                                     current_round=current,
                                     total_rounds=state.total_target)

    def _finish_run(self) -> None:
        state = self._state
        self._sync_progress()
        self.session.finish_run()
        self._log("═" * 40, "HEADER")
        self._log(f"执行结束 — 成功 {self.session.success_count}"
                  f"  ·  失败 {self.session.fail_count}", "HEADER")
        if state is not None and state.unknown_count > 0:
            self._log(f"[统计] 其中 {state.unknown_count} 次提交结果未知"
                      "（按钮已点击但未观察到成功信号），已保守计入失败数。", "WARN")
        self._log("═" * 40, "HEADER")

    def restore_table_from_config(self, restored: dict[int, dict]) -> int:
        """把一份持久化权重恢复成界面上**看得见改得动**的表；返回同步的行数。

        桌面版在续传那条路上调 ``WeightPanel.restore_from_config``，webui 此前只写
        ``session.weight_texts``。而表格是按 ``session.questions`` 渲染的 —— 没探测过时
        那里是空的，于是文本没有归宿，而确认框那句"✅ 上次权重已自动恢复到表格，
        可在配置区检查 / 修改后再启动"是假的：表上一行都没有。
        """
        if not self.session.questions:
            from src.weight_text import reconstruct_questions

            reconstructed = reconstruct_questions(restored)
            if reconstructed:
                self.session.set_questions(reconstructed)
        known = {int(q["q"]) for q in self.session.questions if "q" in q}
        texts: dict[int, str] = {}
        for qi, qcfg in restored.items():
            if not isinstance(qcfg, dict) or int(qi) not in known:
                continue        # 只刷表上有的题号，与桌面版同一条判据
            rendered = format_weights_for_entry(qcfg)
            if rendered:
                texts[int(qi)] = rendered
        if texts:
            self.session.set_weight_texts(texts)
        return len(texts)

    def _apply_resumable_run(self, state: RunState, url: str, db: Any) -> bool:
        """Do not touch the draft before the user explicitly selects resume."""
        try:
            prev = db.find_resumable_run(url[:500])
            if prev is None:
                return True
            rid = int(prev["id"])
            done, fail = db.resume_progress(rid)
            planned = int(prev["total_submissions"])
            limits = db.run_limits(rid) if hasattr(db, "run_limits") else {}
            replay = db.replay_progress(rid) if hasattr(db, "replay_progress") else {}
            if not replay and (not done and not fail or done >= planned):
                return True
            statuses = db.submission_statuses(rid) if hasattr(db, "submission_statuses") else {}
            unknown = list(statuses.values()).count("unknown")
            mode = limits.get("mode", state.mode)
            remaining = attempt_budget(planned, mode != "attempts", limits.get("max_attempts"),
                                       done, fail)
            problem = ""
            try:
                restored = type(db).deserialize_weight_config(prev)
                if (dict(prev).get("weight_config_json") not in (None, "", "{}") and not restored
                        or self._validate_wc and self._validate_wc(restored)):
                    problem = "历史配置无效"
            except Exception:
                restored = {}
                problem = "历史配置损坏"
            anchored = any(item.get("anchor") for item in restored.values())
            if not problem and anchored:
                bound, pending, _, _ = self._resolve_preset(restored)
                if pending or any(q.get("conditional") and q["q"] in bound
                                  for q in self.session.questions):
                    problem = "历史配置尚未唯一匹配，请核对题目"
            if replay or mode not in ("quota", "attempts"):
                problem = "该批次需要从命令行核对并恢复"
            if statuses and set(statuses) != set(range(1, done + fail + 1)):
                problem = "尝试编号不连续"
            if not remaining:
                problem = "次数已耗尽或目标已达成"
            current = state.weight_config_snapshot or {}
            changed = sorted(i for i in set(restored) | set(current)
                             if restored.get(i) != current.get(i))
            differences = ("配置差异题号 " + str(changed) if changed else "配置相同")
            origin = "原批次" if limits else "旧库缺少上限，按当前规则估算"
            msg = (f"Run #{rid} · 已成功 {done} / {planned} 份，失败 {fail - unknown}，"
                   f"未知 {unknown}。{origin}，剩余 {remaining} 次。\\n"
                   f"续传使用原配置（{len(restored)} 题），新建使用当前设置。{differences}。\\n"
                   + (f"不可续传，{problem}。" if problem
                      else f"是否从第 {done + fail + 1} 次尝试继续？"))
            draft = (self.session.form_values(), dict(self.session.weight_texts), self.session.url_revision)
            decision = self._confirm("断点续传", msg)
            if draft != (self.session.form_values(), self.session.weight_texts, self.session.url_revision):
                self._log("等待确认期间设置已更改，请重新核对后启动", "WARN")
                return False
            if decision == "new":
                return True
            if decision is not True or problem:
                self._log(f"已取消启动。{problem}", "WARN")
                return False
            state.mode = mode
            state.attempts_cap = remaining
            state.resume_start_idx = done + fail + 1
            state.run_id = rid
            state.success_count = done
            state.fail_count = fail
            state.unknown_count = unknown
            state.total_target = planned
            state.manual_submit = state.manual_submit or bool(limits.get("manual"))
            self._imported_struct = copy.deepcopy(restored)
            if anchored:
                self._bind_preset(restored)
            else:
                self.session.weight_texts.clear()
                self.session.sources = {i: "历史（仅按题号）" for i in restored}
                self._bound = copy.deepcopy(restored)
                self.restore_table_from_config(restored)
            state.weight_config_snapshot = RunState.snapshot_weight_config(self._bound)
            self._log(f"[续传] 恢复 Run #{rid}，剩余 {remaining} 次尝试", "OK")
            return True
        except Exception as e:
            self._log(f"检查可恢复批次失败，启动已取消。{e}", "WARN")
            return False


def _text_owned_keys_for(ptype: Any) -> tuple[str, ...]:
    """该题型的配置键里，**表格第 4 列文本实际能表达**的子集。

    合并时"解析结果缺席"只有对这些键才意味着"用户清空了格子"——
    其余键（count_options / dimension …）表格根本表达不了，缺席不能推出来。
    排序题的文本只表达 order（weight_text._sort_entry 的语法），weights
    表达不了 —— 一份同时带两者的配置无法经表格往返保真，见合并处的告警。
    """
    p = str(ptype or "").lower()
    if p in ("sort", "ordering", "rank"):
        return ("order",)
    if p in ("matrix_single", "matrix", "matrix_multi"):
        return ("row_weights",)
    if p in ("text", "input", "textarea", "fillblank"):
        return ("options",)
    return ("weights",)


def _merge_imported_advanced(imported: dict, parsed: dict,
                             known_qnums: set[int] | None = None) -> dict:
    """表格解析结果 ⊕ 导入的结构化配置：高级字段保留，文本字段以表为准。

    - 两边都有的题号：以导入条目为基座，解析结果的键整体覆盖（表格是用户
      当下的意图）；解析结果里缺席的**该题型文本可表达**的键（清空的格子）
      从基座里删掉 —— 判据见 :func:`_text_owned_keys_for`。
    - 只在导入里的题号（未探测 / 表上没有）：原样保留 —— 导入配置可以
      先于探测到达，探测后启动是正常顺序。
    - 只在解析结果里的题号：与旧版一致，直接用。
    """
    merged: dict = {}
    warned_sort_both = False
    for qi, pentry in parsed.items():
        base = imported.get(qi)
        if not isinstance(base, dict):
            merged[qi] = pentry
            continue
        entry = copy.deepcopy(base)
        entry.update(pentry)
        # 排序配置同时带 weights 与 order 时，第 4 列只能渲染其一（渲染侧
        # weights 优先）—— order 没进过表格，缺席不代表被清空：保留并说出来。
        base_type = str(base.get("type", "")).lower()
        sort_both = (base_type in ("sort", "ordering", "rank")
                     and "weights" in base and "order" in base
                     and "order" not in pentry)
        for key in _text_owned_keys_for(pentry.get("type")):
            if key == "order" and sort_both:
                continue
            if key not in pentry and key in entry:
                del entry[key]
        if sort_both and not warned_sort_both:
            warned_sort_both = True
            print(f"  WARNING: Q{qi} 的排序配置同时带 weights 与 order —— "
                  "权重表第 4 列只能表达其一，本次重建保留 order；"
                  "要改固定顺序请直接用 --config 投喂，别经表格改")
        merged[qi] = entry
    for qi, entry in imported.items():
        try:
            qi_int = int(qi)
        except (TypeError, ValueError):
            continue
        if qi_int in merged:
            continue
        merged[qi_int] = copy.deepcopy(entry)
        if known_qnums is not None and qi_int in known_qnums:
            # 表上有这题但解析没产出：文本字段删除（用户清空的格子不许复活）
            for key in _text_owned_keys_for(entry.get("type")):
                merged[qi_int].pop(key, None)
    return merged


def format_weights_for_entry(qcfg: dict) -> str:
    """cfg dict → 权重表第 4 列的字符串。是解析的逆运算，步骤 4 与正向一起抽走共用。"""
    weights = qcfg.get("weights")
    if weights:
        return ",".join(
            f"{w:.4f}" if isinstance(w, (int, float)) and float(f"{w:.4f}") == w else str(w)
            for w in weights
        )
    options = qcfg.get("options")
    if options:
        return ",".join(str(x) for x in options)
    row_weights = qcfg.get("row_weights")
    if isinstance(row_weights, dict) and row_weights:
        # 键域有两种：GUI/JSON 配置的行号（"1"、2）与矩阵量表的提交槽名（"q3_0"）。
        # 直接 sorted() 在两种键混用时 int 对 str 互比 → TypeError，整张表渲染死掉。
        # 排序只为了显示稳定：数字键在前按数值、槽名键在后按字典序。
        lines = [
            f"{rk}:{','.join(str(x) for x in row_weights[rk])}"
            for rk in sorted(
                row_weights,
                key=lambda k: (0, int(k)) if str(k).isdigit() else (1, str(k)),
            )
        ]
        return " | ".join(lines)
    # v4.2 全面审查 P1-4：排序题的固定顺序也要渲染回第 4 列 —— 解析侧
    # （weight_text._sort_entry）本来就认逗号分的顺序串，渲染侧此前却漏了它，
    # 于是导入/续传恢复的排序配置在表上永远显示成空格子、重建时静默丢失。
    order = qcfg.get("order")
    if order:
        return ",".join(str(x) for x in order)
    return ""
