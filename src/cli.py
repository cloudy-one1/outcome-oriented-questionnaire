"""命令行入口：批量提交循环（v2.0 增强版）。

相比 v1 新增 CLI 参数：
    -c, --config PATH        从 JSON 加载权重配置（config_io.load_weight_config → 热更新）
    --save-config PATH       运行结束后把当前 WEIGHT_CONFIG 保存为 JSON 模板
    -H, --history PATH       指定 SQLite 历史记录库路径（启用 SubmissionHistory）
    --stats                  结束时打印全库统计（总成功率/总提交数等）

创建浏览器驱动 → 循环执行问卷提交 → 打印统计结果。
支持 Ctrl+C 优雅退出。
支持通过参数选择 Edge 或 Chrome（Chrome 可切换 undetected-chromedriver 模式）。

依赖说明：
    - selenium 是运行时强依赖（真正 run 需要），但 import 期不强绑；
      这样 parse_args 的单测能在无 selenium 环境下通过。
    - .browser / .pipeline / .utils 均延迟到 main() 内再导入。
v4.5 三拆：argparse 定义、类型校验与预约等待在 :mod:`src.cli_args`，收尾报告
（实测 α / drift 摘要）在 :mod:`src.cli_report`。两者都以原名再导出到本命名空间
—— tests 对 ``cli._sleep_until`` / ``cli._report_reliability`` 的打桩、
``run_cli.py`` 与 pyproject entry point 的 ``src.cli:main`` 不因搬家而变。
本模块只留批次编排：浏览器生命周期、三态记账循环、断点续传接续、本模块只留批次编排：浏览器生命周期、三态记账循环、断点续传接续、入口 main()。
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, NoReturn

# v4.5 三拆的再导出：main() 用到的名字直接调用；带 noqa 的是 tests 直接引用
# 的常量/类型函数，搬走会让 ``cli._START_AT_SLICE`` 这类既有接缝断掉
from .cli_args import (
    _START_AT_FORMATS,         # noqa: F401 - 再导出：tests/test_runtime_forms 引用
    _START_AT_PROGRESS_EVERY,  # noqa: F401 - 再导出：同上
    _START_AT_SLICE,           # noqa: F401 - 再导出：同上
    _browser_type,             # noqa: F401 - 再导出：parse_args 的 type 校验器
    _positive_int,
    _sleep_until,
    _start_at,                 # noqa: F401 - 再导出：tests/test_runtime_forms 引用
    parse_args,
)
from .cli_report import _report_reliability, print_drift_report
from .config import (
    DEFAULT_BROWSER,
    DEFAULT_TOTAL_SUBMISSIONS,
    DEFAULT_USE_UC,
    WEIGHT_CONFIG,
    set_active_batch_config,
)
from .exceptions import (
    TRANSIENT_DOM_EXCEPTIONS,
    SubmissionAborted,
    format_exc_log,
    raise_non_recoverable,
)
from .models import RunState, SubmitOutcome, attempt_budget
from .platforms import unsupported_url_notice

from . import anchoring  # v4.5 锚点未命中提示：去重窗口按批次复位
from . import distribution  # v3.2 投递分布在线纠正（默认关，--drift-correct 开）
from . import quota  # v4.2 配额调度（默认关，--quota 开；设计稿 docs/design/DESIGN_quota_scheduling.md）
from . import reverse_fill  # v3.2 真实答卷回放（--replay-file）
from . import plan as alpha_plan  # v3.2 信度控制（--alpha-target）


def _close_history_quietly(history_db: Any) -> None:
    """关闭历史库；清理失败只留痕，不改变原退出码。"""
    if history_db is None:
        return
    try:
        history_db.close()
    except Exception as exc:
        raise_non_recoverable(exc)
        print("  " + format_exc_log(exc, action="关闭历史库"))


def _exit_with_history_close(history_db: Any, code: int) -> NoReturn:
    """CLI 的统一出口：先收 SQLite，再抛 ``SystemExit``。"""
    _close_history_quietly(history_db)
    raise SystemExit(code)


def _quit_quietly(driver) -> None:
    """关闭浏览器；失败时强杀驱动进程，绝不向上抛。

    调用点全部在清理路径（重建 driver / 周期性重启 / finally 收尾），
    这里抛出会把一次已成功的提交变成批次崩溃。

    v2.6：此前各处手写 ``try: driver.quit() except: pass``。quit() 失败时
    旧 driver 被解绑、再无人引用，浏览器 + 驱动进程就此孤儿化且**无任何痕迹** ——
    而 RESTART_BROWSER_EVERY=30 的长批次里，恰恰是内存堆积严重时 quit() 最容易失败，
    600 份能泄漏 20 个浏览器。现在至少把驱动进程按掉并留一行日志。
    """
    from .exceptions import format_exc_log

    exc: BaseException | None = None
    try:
        driver.quit()
    except TRANSIENT_DOM_EXCEPTIONS as e:
        exc = e
    except Exception as e:  # noqa: BLE001 - 清理路径，只排除不可恢复的终止信号
        raise_non_recoverable(e)
        exc = e
    if exc is None:
        return                       # 正常关闭，什么都不做

    # quit() 失败 → 直接终止 WebDriver 服务进程（浏览器会随之退出）
    killed = False
    try:
        proc = getattr(getattr(driver, "service", None), "process", None)
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
            killed = True
    except Exception:
        killed = False

    print("  " + format_exc_log(
        exc,
        action="driver.quit",
        recovery="已强杀驱动进程" if killed
        else "无法终止驱动进程，浏览器可能残留，需手工清理",
    ))


def _cleanup_browser_state(driver) -> None:
    """清理浏览器状态（Cookie / LocalStorage / SessionStorage）。

    实现已收敛到 ``src.browser.cleanup_browser_state``（CLI/GUI 共用一份）；
    这里保留薄壳以延迟 selenium 依赖导入（parse_args 单测无需 selenium）。
    """
    from .browser import cleanup_browser_state
    cleanup_browser_state(driver)


@dataclass
class RoundOutcome:
    """一份提交的收尾结果，供 ``run_batch(on_round=...)`` 回调消费。

    存在意义：GUI 需要在每轮结束后刷日志 + 进度条，此前它的做法是把整个
    run_batch 循环复刻一份。有了这个回调载荷，GUI 只剩"读字段、更新界面"。
    """

    index: int                 # 绝对第几份（续传时从 resume_start_idx 起算）
    outcome: SubmitOutcome | str
    """三态之一，或引擎内部标记：'error'（本轮抛异常）、'browser_dead'（浏览器重建）、
    'aborted'（用户在轮内请求停止，该份未提交、不计入成功也不计入失败）"""
    message: str = ""          # 一行人类可读摘要（GUI 直接显示）
    state: "RunState | None" = None   # 实时状态引用（计数器已更新）

    @property
    def is_success(self) -> bool:
        return self.outcome == "success"


def _start_run_quietly(
    history_db: Any,
    survey_url: str,
    total_submissions: int,
    browser: str,
    use_uc: bool,
    weight_config: dict | None,
    log: "Callable[[str], None]",
) -> int | None:
    """写 runs 起点；IO 类失败降级为"本次不记录历史"，代码 bug 照旧上抛。

    建议 5.1 / 5.3 的分层：OSError（磁盘/权限/DB 损坏）允许降级继续跑，
    ValueError/KeyError 等数据契约错误必须暴露。
    """
    try:
        return int(history_db.start_run(
            survey_url=survey_url,
            total_submissions=int(total_submissions),
            browser=browser,
            use_uc=bool(use_uc),
            weight_config=weight_config,
        ))
    except OSError as _e:
        log("  " + format_exc_log(
            _e, action="history.start_run", recovery="降级为本次不记录历史，继续运行",
        ))
        return None
    except Exception as _e:  # noqa: BLE001 - 先排除不可恢复的终止信号
        raise_non_recoverable(_e)
        log("  " + format_exc_log(
            _e, action="history.start_run", recovery="降级为本次不记录历史，继续运行",
        ))
        return None


def run_batch(
    survey_url: str = "",
    total_submissions: int = DEFAULT_TOTAL_SUBMISSIONS,
    *,
    browser: str = DEFAULT_BROWSER,
    use_uc: bool = DEFAULT_USE_UC,
    history_db: Any | None = None,
    weight_config: dict | None = None,
    no_record_text: bool = False,
    target_success: bool = False,
    max_attempts: int | None = None,
    resume_run_id: int | None = None,
    resume_done: int = 0,
    resume_fail: int = 0,
    state: RunState | None = None,
    on_round: "Callable[[RoundOutcome], None] | None" = None,
    log: "Callable[[str], None] | None" = None,
    stop_check: "Callable[[], bool] | None" = None,
    error_suffix: str = "",
    headless: bool = False,
    user_data_dir: str | None = None,
    max_total_seconds: float | None = None,
    rescue_gaps: bool = False,
    manual_submit: bool = False,
    quota_mode: bool = False,
    fallback_locate: bool = False,
) -> tuple[int, int]:
    """批量执行指定份数的问卷提交 —— **CLI 与 GUI 共用的唯一批次引擎**。

    说明：selenium / 浏览器驱动等重型依赖在函数内部延迟导入，
         保证 parse_args() 的单测无需装 selenium 也能通过。

    V2.6：GUI 的 ``gui/app.py::_run_loop`` 原本把本函数的 11 步逐字复刻了一份
    （170 行）。重复的代价已经用两个真实 bug 付过账：v2.4 的 ``lock`` 漏传要在
    两处各修一次，v2.5 的 ``no_record_text`` / 单轮异常韧性 / 崩溃优先级又是三处
    双份修改。下面三个回调就是让 GUI 得以删掉那份副本的接缝。

    V2.6 参数（GUI 接缝，CLI 全部不传即保持原行为）：
        state      : 外部预先构造好的 RunState（GUI 已把 browser / 续传 /
                     no_record_text / attempts_cap 填进去）。传入时本函数**直接用它**，
                     且不再从 resume_* 推导计数 —— 续传状态由调用方负责。
                   为 None 时按 resume_* 新建（CLI 路径）。
        on_round   : 每完成一份回调一次 ``RoundOutcome``，供 UI 刷日志与进度条。
        log        : 文本输出目的地，默认 ``print``。GUI 传自己的日志面板方法。
        stop_check : 返回 True → 优雅停止。三个生效点（v3.0 起）：
                     ① 每轮开始前（v2.6 起）；② 轮内逐题边界与每题之间的思考停顿
                     （v3.0 起，见 SubmissionAborted —— 该份不提交、不计失败，
                     以 'aborted' 回调后结束批次）；③ 轮间 human_pause 的 abort_check。
                     返回 True → mark_interrupted 并结束批次。
        error_suffix : 追加到 runs.error_message 尾部的备注（GUI 用它标注
                     "GUI · browser=edge uc=False"）。CLI 不传，保持原样。

    v3.0 运行形态参数（都只在 CLI 传）：
        headless        : 无头浏览器。问卷星对无头敏感，且**智能验证一出现就判
                          本轮失败**（无头里没有"抬手就能拉滑块的那个人"）。
        user_data_dir   : 浏览器 profile 目录，跨批次复用登录态与磁盘痕迹。
                          同一目录不能被两个实例同时占用，所以队列是顺序跑的。
        max_total_seconds : 整批墙钟上限。到点按"优雅停止"处理：mark_interrupted
                          后结束，因此下次 --resume 能接着跑（区别于崩溃的 failed）。

    v3.1 参数（同样只在 CLI 传）：
        rescue_gaps     : 补漏轮。完整度自检拦下"平台标了必答、我们整题没探测到"的
                          题时，先等在场的人工在浏览器窗口里补答，补齐了才点提交。
                          默认 False —— 那时行为与 v3.0 逐位一致（判失败、不点提交）。

    v3.3 参数（manual_submit：CLI 与 Web 控制台都传；rescue_gaps 仍只在 CLI 传）：
        manual_submit   : 人工提交。答完、跑完三道提交前判据之后不自己点提交，而是
                          把提交按钮滚进视野停住，由在场的人核对（要改的直接改）后
                          **自己点**。成功与否仍走同一套三态判定（人提交的份与自动
                          提交的份必须可比）；等到超时没人点 = 这一份没交出去 → 计失败。
                          CLI 侧与 headless 互斥，互斥在 main() 动手前就退掉；Web
                          宿主没有无头形态（v4.1 起由表单开关传入）。
                          默认 False —— 那时行为与此前逐位一致。

    V2 参数：
        history_db : SubmissionHistory 实例或 None；非 None 时会
                     start_run → 逐题 record_answer → finish_run 完整落盘。
    V2.1 参数：
        weight_config : 启用 history 时把当前 WEIGHT_CONFIG 一并持久化到
                        runs.weight_config_json，下次 CLI 调用可用 --resume 恢复。
    V2.4 参数（断点续传 --resume，仅当未传 ``state`` 时生效）：
        resume_run_id : 非 None 时复用该 runs 行（不新建），计数在其上累计。
        resume_done   : 上次已完成的成功份数（success_count 绝对起点；
                        submission_index 从 resume_done+resume_fail+1 接续编号）。
        resume_fail   : 上次已累计的失败份数（fail_count 绝对起点）。
    V2.2 参数（审查整改）：
        no_record_text : True 时填空题答案不会写入 SQLite（隐私保护，避免
                          明文保存用户自定义的姓名/手机/邮箱等敏感内容）。
        target_success : 审查 P2-2 语义厘清 ——
                          False（默认）：``total_submissions`` 解释为
                          "总尝试次数"，跑满 N 次即结束（不论成功失败，旧行为）。
                          True：``total_submissions`` 解释为"目标成功提交数"，
                          循环会持续到 ``success_count == total_submissions`` 为止，
                          并以 ``max_attempts`` 作为最大尝试次数上限防止死循环。
        max_attempts   : 仅当 ``target_success=True`` 时生效；为 None 时
                          默认 ``total_submissions * 2``（最多 2 倍尝试达成目标）。
                          防止极端失败场景下死循环刷接口。

    返回值（审查 P1-1 修复）：
        (success_count, fail_count) ——
        其中 fail_count 包含 "failed" 和 "unknown" 两类，
        "unknown" 会单独打印一行 UNKNOWN 以便事后复盘。
        run_one_submission 返回 "success" / "failed" / "unknown" 三态字符串。
    """
    # v4.2 全面审查 P1-3：把本批次快照挂成「活动批次配置」，生成器 / 计划 / 锚定
    # 报告都改读它（effective_weight_config）—— 运行中的热更新（Web 端导入等）
    # 改的只是全局，不能穿透进正在执行的批次。weight_config=None（CLI 未配
    # --config）时落回全局，与旧版行为一致。finally 必摘，防止残留到下一批。
    set_active_batch_config(weight_config)
    try:
        return _run_batch_inner(
            survey_url=survey_url,
            total_submissions=total_submissions,
            browser=browser,
            use_uc=use_uc,
            history_db=history_db,
            weight_config=weight_config,
            no_record_text=no_record_text,
            target_success=target_success,
            max_attempts=max_attempts,
            resume_run_id=resume_run_id,
            resume_done=resume_done,
            resume_fail=resume_fail,
            state=state,
            on_round=on_round,
            log=log,
            stop_check=stop_check,
            error_suffix=error_suffix,
            headless=headless,
            user_data_dir=user_data_dir,
            max_total_seconds=max_total_seconds,
            rescue_gaps=rescue_gaps,
            manual_submit=manual_submit,
            quota_mode=quota_mode,
            fallback_locate=fallback_locate,
        )
    finally:
        set_active_batch_config(None)
        quota.enable(False)


def _run_batch_inner(
    survey_url: str = "",
    total_submissions: int = DEFAULT_TOTAL_SUBMISSIONS,
    *,
    browser: str = DEFAULT_BROWSER,
    use_uc: bool = DEFAULT_USE_UC,
    history_db: Any | None = None,
    weight_config: dict | None = None,
    no_record_text: bool = False,
    target_success: bool = False,
    max_attempts: int | None = None,
    resume_run_id: int | None = None,
    resume_done: int = 0,
    resume_fail: int = 0,
    state: RunState | None = None,
    on_round: "Callable[[RoundOutcome], None] | None" = None,
    log: "Callable[[str], None] | None" = None,
    stop_check: "Callable[[], bool] | None" = None,
    error_suffix: str = "",
    headless: bool = False,
    user_data_dir: str | None = None,
    max_total_seconds: float | None = None,
    rescue_gaps: bool = False,
    manual_submit: bool = False,
    quota_mode: bool = False,
    fallback_locate: bool = False,
) -> tuple[int, int]:
    """run_batch 的本体（文档见 run_batch）；配置快照的挂/摘由外层包装负责。"""
    # ----- 延迟导入（运行时强依赖） -----
    from selenium.common.exceptions import (  # noqa: F401 - 供下方 except 分支使用
        InvalidSessionIdException,
        NoSuchWindowException,
        WebDriverException,
    )

    from .browser import BROWSER_TYPES, create_driver  # noqa: F401
    from .config import (
        RESTART_BROWSER_EVERY,
        ROUND_LONG_PAUSE_HI,
        ROUND_LONG_PAUSE_LO,
        ROUND_LONG_PAUSE_PROB,
        ROUND_WAIT_HI,
        ROUND_WAIT_LO,
        ROUND_WAIT_MU,
        ROUND_WAIT_SIGMA,
    )
    from .pipeline import run_one_submission
    from .utils import ManualHoldLock, human_pause

    def _log(msg: str) -> None:
        (log or print)(msg)

    # v3.0 平台层：域名对不上已适配平台时，批次一定会失败在"探测题目结构"，
    # 而日志看上去像"DOM 适配出了问题"。提前一行说清楚，不拦停（分享域名变体多）。
    _notice = unsupported_url_notice(survey_url)
    if _notice:
        _log(_notice)

    # 首次创建浏览器实例
    driver_kwargs = {"use_uc": use_uc, "headless": headless,
                     "user_data_dir": user_data_dir}
    done = state.success_count if state is not None else resume_done
    failed = state.fail_count if state is not None else resume_fail
    previous_id = state.run_id if state is not None else resume_run_id
    attempts_cap = (state.attempts_cap if state is not None else
                    attempt_budget(total_submissions, target_success, max_attempts, done, failed))
    replaying = reverse_fill.replaying()
    if previous_id is not None and history_db is not None and hasattr(history_db, "replay_progress"):
        if history_db.replay_progress(previous_id) and not replaying:
            raise reverse_fill.ReplayBlocked("历史批次是回放任务，须核对原文件")
    reverse_fill.prepare_batch(history_db, previous_id, done, failed)
    if attempts_cap <= 0 or (target_success and done >= total_submissions):
        _log("[达成] 已达目标" if done >= total_submissions else "[上限] 次数耗尽，未启动浏览器")
        return done, failed
    driver = None

    # V2.4 修复：人工介入锁贯穿整轮批次（验证码等待期间 pipeline 依赖它避免误判超时）。
    # 此前 v2.3 重构后本函数从未创建 lock 也未传入 run_one_submission，
    # 导致 CLI 首次提交即 TypeError（P0 级回归）。
    lock = ManualHoldLock()

    # 审查 P2-2：target_success 模式下决定循环上限
    #   - 默认模式：total_submissions 解释为"总尝试次数"，跑满即结束（旧行为）
    #   - target_success=True：total_submissions 是"目标成功数"，循环直到达成
    #     或 max_attempts 用尽（防死循环），submission_index 仍递增以保 history 连续
    # V2.4 续传：resume_done 计入两侧上限（剩余尝试 = 原上限 - 已完成）
    # 审查 P3-4 修正口径：两个分支的上限都是**尝试次数**语义，而上一次批次已经
    # 用掉 done+fail 次尝试。此前只减 done，续传后总尝试数会凭空多出 fail 次
    # （计划 20 份、已完成 12、失败 3 → 旧算法再给 8 次 = 合计 23 次）。

    # 每份问卷各自清零分布统计：开着纠正时不清，上一份问卷的落地比例会来管这一份
    distribution.start_run()
    # v4.2 配额调度（--quota）：每批各建各的账本；N = 目标成功份数
    quota.enable(quota_mode)
    quota.start_run(int(total_submissions))
    reverse_fill.reset_for_survey()   # 同理：列绑定缓存按题号存，换问卷必须清
    alpha_plan.reset_survey()         # 同理：计划矩阵是按当前问卷的题号算出来的
    # v4.5：锚点未命中提示的去重窗口按**批次**复位 —— 长驻宿主（webui）里第二批
    # 的失配不能再被第一批的集合压住，那等于静默降级成等权还没人知道
    anchoring.reset_reported_anchors()
    if target_success:
        _log(f"[模式] 目标成功数 = {total_submissions}，最大尝试次数 = {attempts_cap}"
             + ("（不记录填空文本）" if no_record_text else ""))

    # V2.3 命名整改（建议第四章）：用 RunState 集中管理批次状态,
    # 替代散落的 success/fail/unknown_count/is_interrupted/run_id 等局部变量
    # V2.6：GUI 传入自己的 state 时直接沿用 —— 它的 attempts_cap / run_id /
    # success_count 已由 GUI 的续传对话框算好，不能被这里覆盖。0 是合法的
    # “没有剩余尝试”，不能拿真值判断当成未设置，否则已耗尽的批次会重新跑一整批。
    caller_owned_state = state is not None
    if state is None:
        state = RunState(attempts_cap=attempts_cap)

    # ---- V2：start_run（V2.4 续传时改为复用旧 run，不新建） ----
    if caller_owned_state:
        # GUI 路径：run_id / 计数 / resume_start_idx 都已在 state 里，
        # 仅在还没有 run_id 时补一个起点。
        if history_db is not None and state.run_id is None:
            state.run_id = _start_run_quietly(
                history_db, survey_url, int(total_submissions),
                browser, use_uc, weight_config, _log,
            )
        state.total_elapsed_start = time.perf_counter()
        if history_db is not None and state.run_id is not None:
            if state.resume_start_idx > 1:
                _log(f"[历史] 续传 Run #{state.run_id}（计数沿用上次，不重置）")
            else:
                _log(f"[历史] Run #{state.run_id} 已记录起点")
    elif history_db is not None and resume_run_id is not None:
        state.run_id = int(resume_run_id)
        state.success_count = int(resume_done)          # 绝对计数，finish_run 覆写为累计值
        state.fail_count = int(resume_fail)
        # v4.1：起点必须跳过全部已消费的尝试（成功 + 失败/unknown）。
        # 此前只加 resume_done，失败轮的 submission_index 会被新尝试撞号，
        # record_answer 的 INSERT OR REPLACE 会把旧失败明细覆盖掉。
        state.resume_start_idx = int(resume_done) + int(resume_fail) + 1
        state.total_elapsed_start = time.perf_counter()
        _log(f"[resume] 续传 Run #{state.run_id}：已完成 {resume_done} 份"
             f"（另有 {resume_fail} 次失败尝试），"
             f"从第 {state.resume_start_idx} 次尝试继续")
    elif history_db is not None:
        state.run_id = _start_run_quietly(
            history_db, survey_url, int(total_submissions),
            browser, use_uc, weight_config, _log,
        )
        state.total_elapsed_start = time.perf_counter()

    if not state.total_elapsed_start:
        state.total_elapsed_start = time.perf_counter()

    # v4.2 配额调度：续传时按历史库把已成功份数消耗的配额扣掉 —— 单一真相与
    # resume_progress 相同（submissions 表 final_status='success' + answers 明细）。
    if (quota.enabled() and history_db is not None and state.run_id is not None
            and int(state.resume_start_idx) > 1):
        try:
            rebuilt = quota.rebuild_consumed(history_db, state.run_id)
            if rebuilt:
                _log(f"[配额] 续传恢复：已按历史成功答卷扣减配额（{rebuilt} 题次）")
        except Exception as _qe:
            raise_non_recoverable(_qe)
            _log("  " + format_exc_log(
                _qe, action="quota.rebuild_consumed",
                recovery="忽略：配额按满账续跑，收尾报告会暴露偏差",
            ))

    def _emit(res: RoundOutcome) -> None:
        """回调 on_round（若给了）—— 计数器已在 state 上更新完毕。"""
        if on_round is not None:
            try:
                on_round(res)
            except Exception as _cb_e:
                # UI 回调失败绝不能拖垮正在跑的批次
                raise_non_recoverable(_cb_e)
                _log("  " + format_exc_log(
                    _cb_e, action="on_round 回调", recovery="忽略，继续批次",
                    submission_index=res.index,
                ))

    def _record_submission(submission_idx: int, final_status: str) -> None:
        """逐份成败落库（v4.1，见 history.record_submission_result）。

        每份出结果**立即**写一行 —— runs.success_count 只在收尾落库，进程被
        强杀时收尾代码不会跑，续传起点必须靠这里的逐份行才算得出来。
        三个会消费尝试的出口都要走到：正常三态、浏览器死亡、单轮 WebDriver
        异常（后两者在下面的 except 分支里同样计一次失败尝试）。
        被中断（SubmissionAborted）的那一份不写：它没被消费，续传要重跑。
        """
        if replaying:
            if history_db is not None and state.run_id is not None:
                try:
                    history_db.finish_replay(state.run_id, submission_idx, final_status,
                                             reverse_fill.mapping_snapshot())
                except Exception as exc:
                    raise_non_recoverable(exc)
                    raise reverse_fill.ReplayBlocked(
                        f"数据第 {reverse_fill.source_row()} 行结果保存失败，需人工核对"
                    ) from exc
            if final_status == "success":
                reverse_fill.mark_consumed(submission_idx)
            return
        if history_db is None or state.run_id is None:
            return
        try:
            history_db.record_submission_result(
                state.run_id, int(submission_idx), final_status,
            )
        except Exception as _e:
            raise_non_recoverable(_e)
            _log("  " + format_exc_log(
                _e, action="history.record_submission_result",
                recovery="忽略，继续批次", submission_index=submission_idx,
            ))

    try:
        mode = "quota" if quota_mode else ("target" if target_success else "attempts")
        if history_db is not None and state.run_id is not None:
            if hasattr(history_db, "save_limits"):
                history_db.save_limits(state.run_id, mode, done + failed + attempts_cap, manual_submit)
            if previous_id is not None and hasattr(history_db, "submission_statuses"):
                statuses = history_db.submission_statuses(state.run_id)
                state.unknown_count = list(statuses.values()).count("unknown")
            if replaying and previous_id is None:
                history_db.start_replay(state.run_id, reverse_fill.file_digest())
        elif replaying and history_db is not None:
            raise reverse_fill.ReplayBlocked("历史写入失败，已停止回放")
        driver = create_driver(browser, **driver_kwargs)
        # 审查 P2-2：循环上限改为 attempts_cap
        # target_success 模式下 success_count == total_submissions 时也跳出
        while state.current_attempt < state.attempts_cap:
            # V2.6：GUI 的"停止"按钮通过 stop_check 轮询生效
            # （CLI 不传该回调，行为不变；Ctrl+C 仍走 KeyboardInterrupt 分支）
            if stop_check is not None and stop_check():
                state.mark_interrupted()
                _log("已停止运行（已成功份数可下次恢复）")
                break

            # v3.0 --max-total-time：到点按优雅停止处理（不是崩溃），因此可续传
            if max_total_seconds is not None and (
                time.perf_counter() - state.total_elapsed_start >= float(max_total_seconds)
            ):
                state.mark_interrupted()
                _log(f"[时限] 已达 --max-total-time={max_total_seconds:.0f}s，"
                     "停止运行（下次 --resume 可继续）")
                break

            # target_success 模式：达成目标成功数即可提前结束
            if target_success and state.success_count >= int(total_submissions):
                _log(f"[达成] 成功数 {state.success_count} 已达目标 "
                     f"{int(total_submissions)}，停止")
                break
            reverse_fill.begin_attempt()
            state.advance_attempt()
            # V2.4 续传：displayed_round = resume_start_idx + current_attempt - 1（绝对第几份）
            displayed_idx = state.displayed_round
            if replaying and history_db is not None and state.run_id is not None:
                history_db.reserve_row(state.run_id, displayed_idx, reverse_fill.source_row())
            if target_success:
                prefix = (f"[尝试{displayed_idx} · "
                          f"成功{state.success_count}/{total_submissions}]")
            else:
                prefix = f"[{displayed_idx}/{total_submissions}]"

            try:
                # V2：把 history_db + run_id + submission_index 通过关键字传进 pipeline
                # 审查 P1-1：run_one_submission 返回 "success" / "failed" / "unknown" 三态
                # 审查 P2-3：no_record_text 透传到 _answer_one_question 屏蔽填空文本落盘
                # V2.4 修复：lock 必传（V2.3 重构后两个入口都漏传 → TypeError 回归）
                outcome = run_one_submission(
                    driver,
                    survey_url,
                    lock,
                    history_db=history_db,
                    run_id=state.run_id,
                    submission_index=displayed_idx,
                    no_record_text=no_record_text,
                    stop_check=stop_check,
                    rescue_gaps=rescue_gaps,
                    manual_submit=manual_submit,
                    fallback_locate=fallback_locate,
                    page_log=_log,
                )

            except SubmissionAborted as _ab:
                # 用户在这份问卷答到一半时点了停止：这一份**从未被提交**，
                # 所以既不计成功也不计失败（计失败会把成功率人为压低）。
                # 批次以 interrupted 闭合，下次 --resume 从这一份重来。
                # v3.0：此前该谓词只在轮间生效，答到一半必须等完整份（≈4.5s/题）。
                _log(f"{prefix} ABORT · {_ab.reason}")
                state.mark_interrupted(_ab.reason)
                _emit(RoundOutcome(
                    index=displayed_idx, outcome="aborted",
                    message=f"已停止：{_ab.reason}", state=state,
                ))
                break

            except (InvalidSessionIdException, NoSuchWindowException):
                if replaying:
                    state.mark_unknown()
                    _record_submission(displayed_idx, "unknown")
                    raise reverse_fill.ReplayBlocked("浏览器断开，当前行需核对") from None
                # 浏览器窗口被用户手动关闭，或进程崩溃 —— 重建 driver 后继续
                _log(f"{prefix} BROWSER_DEAD")
                _quit_quietly(driver)
                driver = create_driver(browser, **driver_kwargs)  # 重新创建浏览器
                state.mark_failure()
                _record_submission(displayed_idx, "failed")
                _emit(RoundOutcome(
                    index=displayed_idx, outcome="browser_dead",
                    message="浏览器断开，已重建后继续", state=state,
                ))
                continue

            except WebDriverException as e:
                if replaying:
                    state.mark_unknown()
                    _record_submission(displayed_idx, "unknown")
                    raise reverse_fill.ReplayBlocked("当前行需核对") from e
                # V2.5：单轮 WebDriver 异常（TimeoutException 等）降级为该份失败，
                # 不再冒泡终止整批。此前第 3/17 轮遇到一次网络慢就会让整个批次
                # 走 mark_crashed → history_status()='failed' → find_resumable_run
                # 拒绝续传，前面已成功的份数被静默丢弃。
                _log(f"{prefix} FAIL")
                _log("  " + format_exc_log(
                    e, action="单次提交", recovery="计该份失败，继续下一份",
                    submission_index=displayed_idx,
                ))
                state.mark_failure()
                _record_submission(displayed_idx, "failed")
                _emit(RoundOutcome(
                    index=displayed_idx, outcome="error",
                    message=f"本轮异常: {type(e).__name__}", state=state,
                ))
                _cleanup_browser_state(driver)
                continue

            # --- 统计本轮结果（审查 P1-1：三态判定；V2.3 用 RunState 集中更新） ---
            # 回放先提交本地事务，再发布成功事件，避免写库失败后显示已完成。
            if replaying:
                _record_submission(displayed_idx, outcome)
            if outcome == "success":
                state.mark_success()
                _log(f"{prefix} OK")
                _emit(RoundOutcome(index=displayed_idx, outcome="success",
                                   message="提交成功", state=state))
            elif outcome == "unknown":
                # 按钮已点击但效果超时 → 保守计为失败，但单独打 UNKNOWN 便于复盘
                state.mark_unknown()
                _log(f"{prefix} UNKNOWN")
                _emit(RoundOutcome(
                    index=displayed_idx, outcome="unknown",
                    message="提交状态未知（按钮已点击但效果超时）", state=state,
                ))
            else:
                state.mark_failure()
                _log(f"{prefix} FAIL")
                _emit(RoundOutcome(index=displayed_idx, outcome="failed",
                                   message="提交失败", state=state))
            if not replaying:
                _record_submission(displayed_idx, outcome)
            if replaying and outcome == "unknown":
                raise reverse_fill.ReplayBlocked(f"数据第 {reverse_fill.source_row()} 行结果未知，请核对")
            if outcome == "success":
                quota.note_success()   # v4.2 B2：报告与告警的成功数同逐份成败口径

            # --- 清理浏览器状态（为下一轮做准备） ---
            _cleanup_browser_state(driver)

            # --- 每 N 轮主动重启浏览器 ---
            # 原因：长时间运行会导致浏览器内存堆积，最终崩溃。
            if state.current_attempt % RESTART_BROWSER_EVERY == 0:
                _log(f"{prefix} RESTART")
                _quit_quietly(driver)
                driver = create_driver(browser, **driver_kwargs)

            # --- 轮次间隔：正态分布 + 5% 概率真的去"看手机/喝水" ---
            # V2.6：传入 stop_check，用户点停止时不必等满整段高斯停顿
            human_pause(
                ROUND_WAIT_MU, ROUND_WAIT_SIGMA,
                ROUND_WAIT_LO, ROUND_WAIT_HI,
                long_pause_prob=ROUND_LONG_PAUSE_PROB,
                long_lo=ROUND_LONG_PAUSE_LO,
                long_hi=ROUND_LONG_PAUSE_HI,
                abort_check=stop_check,
            )

    except reverse_fill.ReplayBlocked:
        state.mark_interrupted()
        raise
    except KeyboardInterrupt:
        # 用户按下 Ctrl+C → 优雅退出（审查 P1-3：标记 interrupted 而非 finished）。
        # v4.2：标记后**继续上抛** —— 此前吞掉后正常返回，批次的 fail==0 时 main
        # 以退出码 0 收场，与预约等待期"中断退非零，别让 cron 以为跑成了"的口径
        # 相悖。finally 的 finish_run 在栈展开时照常执行，history 不缺收尾。
        state.mark_interrupted()
        _log("\n用户中断")
        raise

    except Exception as e:
        # V2.4：未捕获异常 → 批次记 failed（此前会被误标 finished 污染成功率）。
        # CLI 保持"崩溃带 traceback"的既有行为（原样上抛）；
        # GUI 走 on_round 之外的 finally 收尾，标记后不再上抛（由调用方决定）。
        state.mark_crashed(f"{type(e).__name__}: {e}")
        raise

    finally:
        reason = state.history_status()
        if reason == "finished" and target_success and state.success_count < total_submissions:
            reason = "exhausted"
            _log(f"[上限] 尝试次数已耗尽，目标未达成，缺 {total_submissions - state.success_count} 份")
        # ---- V2：finish_run（无论成功/失败/中断都要写） ----
        if history_db is not None and state.run_id is not None:
            try:
                total_elapsed = time.perf_counter() - state.total_elapsed_start
                # V2.3：状态判定下沉到 RunState.history_status / history_error_message
                # 审查 P1-3：Ctrl+C → status='interrupted'（区别于 finished/failed）
                #            历史模块 find_resumable_run 会把 interrupted/running 都视作可恢复
                if hasattr(history_db, "set_end_reason"):
                    history_db.set_end_reason(state.run_id, reason)
                history_db.finish_run(
                    run_id=state.run_id,
                    success_count=state.success_count,
                    fail_count=state.fail_count,
                    total_elapsed_seconds=max(0.0, total_elapsed),
                    status=state.history_status(),
                    error_message=state.history_error_message(suffix=error_suffix),
                )
            except OSError as _e2:
                # 建议 5.1：IO/磁盘异常允许降级；ValueError/KeyError 往上抛
                _log("  " + format_exc_log(
                    _e2, action="history.finish_run",
                    recovery="忽略，统计结果仍已输出",
                    run_id=state.run_id,
                ))
            except Exception as _e2:
                # 建议 5.3：Ctrl+C/SystemExit 必须上抛
                raise_non_recoverable(_e2)
                # 其他异常：统一格式日志
                _log("  " + format_exc_log(
                    _e2, action="history.finish_run",
                    recovery="忽略，统计结果仍已输出",
                    run_id=state.run_id,
                ))

        # UNKNOWN 分项统计日志（便于事后复盘服务端是否真未收到提交）
        if state.unknown_count > 0:
            _log(f"[统计] 其中 {state.unknown_count} 次提交结果未知"
                 f"（按钮已点击但未观察到成功信号），已保守计入失败数。")

        # v4.2 配额调度（--quota）：收尾必须报兑现情况 —— 缺口说明尝试上限先到
        for _quota_line in quota.progress_report():
            _log(_quota_line)

        # v4.5：「UNKNOWN 不占配额」是 quota.py 的成文语义，但账本可能偏小这件事
        # 必须喊出来 —— 服务端可能已收卷而账本不知道，实际落地比例会偏向未满格。
        # 修语义（把 unknown 记进账本）会在另一头失守（没收下的份占掉名额），
        # 这里选择诚实播报而不是改账。
        if quota.enabled() and state.unknown_count > 0:
            _log(f"[配额] 有 {state.unknown_count} 份 UNKNOWN 未计入账本 —— "
                 "服务端可能已收卷，实际落地比例可能略偏（精确收敛的已知边界）")

        # 无论如何都要关闭浏览器，避免进程残留
        if driver is not None:
            _quit_quietly(driver)

    return state.success_count, state.fail_count


def main(argv: list[str] | None = None) -> None:
    """CLI 主入口函数（v2.0：支持 --config / --history / --stats；
    V2.2 审查整改：支持 --no-record-text / --target-success / --max-attempts）。

    优先级：命令行参数 > config.py 中的默认值。

    参数：
      argv : 模拟的 sys.argv[1:]；为 None 时使用真实 sys.argv[1:]
    """
    args = parse_args(argv)
    reverse_fill.end_replay()
    alpha_plan.end_session()

    # v4.2：-n 的哨兵解析必须放在任何消费点之前 —— count_explicit 记录"用户
    # 有没有显式传 -n"，随后把默认值落定供下面 alpha/replay/TOTAL_SUBMISSIONS 用。
    # 此前靠"值 != 默认值"判断，显式 `-n 17`（恰好等于默认）被当成没传。
    count_explicit = args.count is not None
    if args.count is None:
        args.count = DEFAULT_TOTAL_SUBMISSIONS

    # V2.4：URL 必填（合规——不再内置真实线上问卷作为默认值）
    # v3.0：--url-file 也算给了 URL
    if not (args.url and str(args.url).strip()) and not args.url_file:
        print("[error] 必须通过 -u/--url 或 --url-file 指定问卷 URL")
        sys.exit(2)

    # v3.3 人工提交要的是"坐在窗口前的人"，无头下根本没有这个人 —— 与 --headless
    # 同时给不是取其一，是配置错了，所以在动手前就退掉（与 --config 校验同一口径）。
    if getattr(args, "manual_submit", False) and bool(getattr(args, "headless", False)):
        print("[error] --manual-submit 与 --headless 互斥：无头模式下没有能点提交的人")
        sys.exit(2)

    # v3.2 投递分布在线纠正：显式开关，默认关（见 src/distribution.py 的 WHY）
    if getattr(args, "drift_correct", False):
        distribution.enable(True)
        print("[drift] 在线纠正已开启：只统计提交成功的份，"
              "因子夹 ±1/3、前 8 份完全不纠正")

    # v4.2 配额调度：与纠正/信度计划/回放互斥 —— 三者都在改"这份答什么"，叠加语义不明
    if getattr(args, "quota", False):
        if getattr(args, "drift_correct", False):
            print("[error] --quota 与 --drift-correct 互斥：配额已经把落地分布"
                  "钉死在配置上，纠正没有东西可纠，叠加只会互相打架")
            sys.exit(2)
        if getattr(args, "alpha_target", None) is not None:
            print("[error] --quota 与 --alpha-target 互斥：维度题的配额本就由"
                  "计划矩阵管，两套配额记账会各自扣各自的账")
            sys.exit(2)
        if getattr(args, "replay_file", None):
            print("[error] --quota 与 --replay-file 互斥：回放份的答案来自"
                  "答卷表、不走配额账，混跑的兑现报告说不清缺口来自哪一边")
            sys.exit(2)
        quota.enable(True)
        # C1 语义（按明确成功兑现）要求循环跑到 N 份成功 —— 隐含 target-success
        args.target_success = True
        print("[配额] 配额调度已开启：单选/下拉恰好按配置比例兑现到成功份数上，"
              f"-n {args.count} 解释为目标成功份数（failed/UNKNOWN 不占配额）")

    # v3.2 信度控制：目标 α 越界要在动手前说清楚，别等建计划时抛 ValueError
    if getattr(args, "alpha_target", None) is not None:
        target = float(args.alpha_target)
        if not 0.60 <= target <= 0.95:
            print(f"[error] --alpha-target 只接受 0.60~0.95，收到 {target:.2f}"
                  " —— 低于 0.60 没有控制价值，高于 0.95 的题目之间基本就是重复")
            sys.exit(2)
        alpha_plan.configure(target, int(args.count))
        print(f"[信度] 目标 α = {target:.2f}，本次 {args.count} 份"
              "；维度归属取权重配置里的 dimension")

    # v3.2 真实答卷回放：装载失败必须现在就说，等跑完几份才发现"表根本没读进来"
    # 等于白提交了几份收不回来的数据。
    if getattr(args, "replay_file", None) and not args.resume:
        try:
            notes = reverse_fill.begin_replay(args.replay_file, args.count)
        except Exception as e:
            print(f"[error] 答卷表读不进来（{args.replay_file}）: "
                  f"{type(e).__name__}: {e}")
            sys.exit(2)
        for _note_line in notes:
            print(_note_line)
        print(f"[replay] 已装载 {reverse_fill.remaining_rows()} 行答卷数据")

    SURVEY_URL = (args.url or "").strip()
    TOTAL_SUBMISSIONS = args.count
    BROWSER = args.browser
    USE_UC = args.use_uc

    # 权重配置的加载/校验在 --config 与 --resume 两条路径上都要用
    from .config_io import (
        apply_weight_config,
        load_weight_config,
        validate_weight_config,
    )

    # ---------- V2：--config 加载并热更新权重 ----------
    cfg_meta = None
    if args.config:
        try:
            cfg_dict, cfg_meta = load_weight_config(args.config)
            problems = validate_weight_config(cfg_dict)
            if problems:
                # CLI 是批量入口，一旦跑错代价是真实提交数 —— 硬失败而非警告
                print(f"[config] 校验未通过（{len(problems)} 项），已拒绝运行：")
                for p in problems[:10]:
                    print(f"  - {p}")
                sys.exit(2)
            apply_weight_config(cfg_dict, replace=True)
            n_q = len(cfg_dict)
            print(f"[config] 已加载权重配置：{args.config}（{n_q} 道题）")
            if cfg_meta.get("name"):
                print(f"[config] 预设名称: {cfg_meta['name']}")
        except (FileNotFoundError, ValueError, OSError) as e:
            # 建议 5.1：只收窄到预期失败（文件不存在/JSON 结构非法/IO 错误）
            # ValueError 覆盖 JSONDecodeError/结构校验错误；其他异常往上抛
            print(f"[config] 加载失败: {type(e).__name__}: {e}")
            sys.exit(2)
        except Exception as e:
            # 建议 5.3：Ctrl+C/SystemExit 必须上抛；其他异常仍按失败退出
            raise_non_recoverable(e)
            print(f"[config] 加载失败: {type(e).__name__}: {e}")
            sys.exit(2)

    # ---------- V2：--history 初始化 SQLite DB ----------
    history_db = None
    if args.history:
        try:
            from .history import SubmissionHistory
            history_db = SubmissionHistory(args.history)
            print(f"[history] 历史记录已启用: {args.history}")
        except OSError as e:
            # 建议 5.1：磁盘/权限/SQLite 打开失败 → 降级为不记录
            print("  " + format_exc_log(
                e, action="history 初始化",
                recovery="取消启动" if args.replay_file or args.resume else "降级为本次不记录历史，继续运行",
                path=args.history,
            ))
            history_db = None
        except Exception as e:
            # 建议 5.3：Ctrl+C/SystemExit 必须上抛
            raise_non_recoverable(e)
            # 其他异常：仍用降级策略
            print("  " + format_exc_log(
                e, action="history 初始化",
                recovery="取消启动" if args.replay_file or args.resume else "降级为本次不记录历史，继续运行",
                path=args.history,
            ))
            history_db = None

    # ---------- V2.4：可选文件日志（logging） ----------
    if args.replay_file and history_db is None:
        if args.history:
            print("[回放] 无法使用指定历史库，已取消启动")
            _exit_with_history_close(history_db, 2)
        print("[回放] 未指定历史库，只能在当前进程保留行进度")
    if args.log_file:
        from .logging_setup import setup_logging
        setup_logging(args.log_file)
        print(f"[log] 运行日志写入: {args.log_file}")

    # ---------- V2.4：--resume 断点续传（读取侧） ----------
    resume_run_id: int | None = None
    resume_done = 0
    resume_fail = 0
    # V2.6：先收尾"进程被强杀"留下的孤儿 running 行。
    # running 被 find_resumable_run 当作可恢复状态，续传一个早已死掉的批次
    # 等于在页面状态未知的前提下重复提交。
    if history_db is not None:
        try:
            reaped = history_db.reap_stale_runs()
            if reaped:
                print(f"[history] 已把 {reaped} 个未正常收尾的批次改判为 failed")
        except OSError as e:
            print("  " + format_exc_log(
                e, action="history.reap_stale_runs", recovery="忽略，继续运行",
            ))
        except Exception as e:  # noqa: BLE001
            raise_non_recoverable(e)
            print("  " + format_exc_log(
                e, action="history.reap_stale_runs", recovery="忽略，继续运行",
            ))
    # 续传时沿用上次批次的计划份数（用户显式 -n 时以用户为准）；
    # run_batch 把 total_submissions 当作「绝对目标份数」，attempts_cap = 目标 - 已尝试
    # （已尝试 = 上次已成功 + 已失败），
    # 若这里仍传 args.count 的默认值，续传会按默认 17 份重新计划。
    # v4.2：count_explicit 改为 argparse 哨兵判定（见 main 开头），
    # "显式传了恰好等于默认值的份数"不再被误判成没传。
    if args.resume:
        if history_db is None:
            print("[resume] --resume 需要配合 -H/--history 指定 DB 路径")
            _exit_with_history_close(history_db, 2)
        prev = history_db.find_resumable_run(SURVEY_URL)
        if prev is None:
            print("[resume] 未找到 24h 内可恢复的未完成批次，按全新批次开始")
        else:
            prev_planned = int(prev["total_submissions"] or 0)
            # v4.1：续传起点按逐份成败表算（resume_progress 单一真相）——
            # 硬崩后 runs.success_count 停在 0 的老洞由此关闭；老批次无逐份行
            # 时该函数自动退回收尾计数，行为与旧版一致。
            prev_done, prev_fail = history_db.resume_progress(int(prev["id"]))
            rid = int(prev["id"])
            replay = (history_db.replay_progress(rid)
                      if hasattr(history_db, "replay_progress") else {})
            if replay and not args.replay_file:
                print("[回放] 原批次须提供原始文件核对进度，已取消启动")
                _exit_with_history_close(history_db, 2)
            if replay or (prev_done + prev_fail > 0 and prev_done < prev_planned):
                resume_run_id = int(prev["id"])
                resume_done = prev_done
                resume_fail = prev_fail
                limits = (history_db.run_limits(resume_run_id)
                          if hasattr(history_db, "run_limits") else {})
                if limits:
                    statuses = history_db.submission_statuses(rid)
                    if set(statuses) != set(range(1, prev_done + prev_fail + 1)):
                        print("[resume] 尝试编号不连续，须先核对历史")
                        _exit_with_history_close(history_db, 2)
                    if limits.get("manual"):
                        if args.headless:
                            print("[resume] 原批次需要人工确认，不能无头运行")
                            _exit_with_history_close(history_db, 2)
                        args.manual_submit = True
                    args.target_success = limits["mode"] != "attempts"
                    args.quota = limits["mode"] == "quota"
                    args.max_attempts = min(limits["max_attempts"], args.max_attempts
                                            or limits["max_attempts"])
                    if args.quota and (args.replay_file or args.drift_correct
                                       or args.alpha_target is not None):
                        print("[resume] 原批次与当前参数冲突")
                        _exit_with_history_close(history_db, 2)
                else:
                    print("[resume] 旧记录未保存模式或上限，使用当前命令规则")
                print(
                    f"[resume] 恢复 Run #{resume_run_id}（状态 {prev['status']}）："
                    f"已成功 {resume_done}/{prev_planned} 份"
                    f"（另有 {resume_fail} 次失败尝试），"
                    f"从第 {resume_done + resume_fail + 1} 次尝试继续"
                )
                if not count_explicit:
                    TOTAL_SUBMISSIONS = prev_planned
                    print(f"[resume] 沿用上次计划份数 {prev_planned}")
                if limits and not args.target_success:
                    TOTAL_SUBMISSIONS = min(TOTAL_SUBMISSIONS, limits["max_attempts"])
                # 权重快照随批次持久化，续传时恢复，保证「最后使用的权重就是用户设置的」
                # --config 显式给出时以文件为准
                if not args.config:
                    snap = history_db.deserialize_weight_config(prev)
                    if ((dict(prev).get("weight_config_json") not in (None, "", "{}") and not snap)
                            or validate_weight_config(snap)):
                        print("[resume] 历史权重快照无效，已取消启动")
                        _exit_with_history_close(history_db, 2)
                    apply_weight_config(snap, replace=True)
                    if snap:
                        print(f"[resume] 已从批次快照恢复权重配置（{len(snap)} 道题）")
            else:
                print("[resume] 上次批次已完成或无有效进度，按全新批次开始")
    if args.resume and getattr(args, "replay_file", None):
        if resume_run_id is None:
            print("[回放] 无可核对的历史进度，不从首行重新执行")
            _exit_with_history_close(history_db, 2)
        try:
            reverse_fill.begin_replay(args.replay_file, TOTAL_SUBMISSIONS)
        except (ValueError, OSError, ImportError, RuntimeError) as exc:
            print(f"[回放] 文件不可读，{exc}")
            _exit_with_history_close(history_db, 2)

    print("=" * 60)
    print(f"问卷 URL : {SURVEY_URL}")
    print(f"提交份数 : {TOTAL_SUBMISSIONS}")
    print(f"浏览器   : {BROWSER.upper()}", end="")
    if BROWSER == "chrome":
        print(f"{' (undetected-chromedriver 优先)' if USE_UC else ' (Selenium 原生)'}")
    else:
        if USE_UC:
            print(" (注：--uc 仅对 Chrome 生效，已忽略)")
        else:
            print()
    if args.config:
        print(f"权重配置 : {args.config}")
    if history_db is not None:
        print(f"历史记录 : {args.history}")
    # V2.2 审查整改：模式提示
    if args.target_success:
        print(f"运行模式 : 目标成功数 {TOTAL_SUBMISSIONS}"
              + (f"，最大尝试 {args.max_attempts or TOTAL_SUBMISSIONS * 2}" ))
    else:
        print(f"运行模式 : 总尝试次数 {TOTAL_SUBMISSIONS}（成功与否都跑满）")
    if args.no_record_text:
        print("隐私保护 : 填空题答案不写入 SQLite（--no-record-text）")
    if resume_run_id is not None:
        print(f"断点续传 : Run #{resume_run_id}（已完成 {resume_done} 份）")
    if args.rescue_gaps:
        print("补漏轮   : 完整度自检拦下的必答缺口先等人工补答（--rescue-gaps）")
    if args.manual_submit:
        print("人工提交 : 每一份都停在提交按钮前，由你核对后自己点（--manual-submit）")
    if args.fallback_locate:
        print("降级定位 : 主选择器失配时用题干/属性锚点重定位重试（--fallback-locate）")
    print("=" * 60)

    # ---------- v3.0：--url-file 顺序队列 ----------
    # 队列是**顺序**跑的，而且刻意不做并发：同时开多个浏览器会直接稀释
    # 「正态分布人类行为」这条立身点（README「明确不做」里记着）。
    targets: list[tuple[str, int]] = []
    if SURVEY_URL:
        targets.append((SURVEY_URL, TOTAL_SUBMISSIONS))
    if args.url_file:
        try:
            with open(args.url_file, "r", encoding="utf-8-sig") as _qf:
                _lines = _qf.read().splitlines()
        except OSError as _qe:
            print(f"[queue] 读取 --url-file 失败: {type(_qe).__name__}: {_qe}")
            _exit_with_history_close(history_db, 2)
        for _ln in _lines:
            _line = _ln.strip()
            if not _line or _line.startswith("#"):
                continue
            _u, _sep, _n = _line.partition(",")
            _u = _u.strip()
            if not _u:
                continue
            _count = TOTAL_SUBMISSIONS
            if _n.strip():
                try:
                    _count = _positive_int(_n.strip())
                except argparse.ArgumentTypeError as _ce:
                    print(f"[queue] 跳过非法行 {_line!r}: {_ce}")
                    continue
            targets.append((_u, _count))
        if not targets:
            print("[error] --url-file 里没有任何有效 URL")
            _exit_with_history_close(history_db, 2)
    if len(targets) > 1 and args.resume:
        print("[error] --resume 只对一份问卷有意义，不能与 --url-file 队列同用")
        _exit_with_history_close(history_db, 2)
    if len(targets) > 1 and getattr(args, "replay_file", None):
        # 回放表是按"第 N 份 ↔ 第 N 行"对齐的，而每份问卷的 submission_index 都从 1
        # 重新开始 —— 多份问卷同用一张表会让它们各自都从第一行开始答，
        # 症状是"数据看起来重了一遍"，比报错难发现得多。
        print("[error] --replay-file 只对一份问卷有意义，不能与 --url-file 队列同用")
        _exit_with_history_close(history_db, 2)

    # ---------- v3.1：--start-at 预约开跑 ----------
    # 位置在所有校验之后、启动浏览器之前，两件事都由此成立：
    #   * 坏配置 / 坏队列在**启动那一刻**就红，而不是让人等几小时后才发现白等；
    #   * 第一次 driver.get 一定发生在 T 之后（run_batch 里才建浏览器），
    #     而 --max-total-time 的计时也在 run_batch 里开始 → 它天然从 T 起算。
    if args.start_at is not None:
        try:
            _sleep_until(args.start_at)
        except KeyboardInterrupt:
            # 还没提交过任何一份，也没有浏览器要收尾：非零码退出，别让 cron 以为跑成了
            print("\n[预约] 等待开跑期间被中断 → 本次一份都没提交")
            _exit_with_history_close(history_db, 1)

    total_success = 0
    total_fail = 0
    try:
        for _ti, (_url, _count) in enumerate(targets, 1):
            if len(targets) > 1:
                print(f"\n[{_ti}/{len(targets)}] {_url[:70]}（{_count} 份）")
            reported: list[int] = []

            def remember_run(outcome: RoundOutcome, ids: list[int] = reported) -> None:
                if outcome.state is not None and outcome.state.run_id is not None:
                    ids[:] = [int(outcome.state.run_id)]

            report = bool(getattr(args, "report_alpha", False))
            alpha_target = getattr(args, "alpha_target", None)
            if alpha_target is not None:
                alpha_plan.configure(float(alpha_target), _count)
            success, fail = run_batch(
                _url,
                _count,
                browser=BROWSER,
                use_uc=USE_UC,
                history_db=history_db,
                weight_config=dict(WEIGHT_CONFIG) if WEIGHT_CONFIG else None,
                no_record_text=args.no_record_text,
                target_success=args.target_success,
                max_attempts=args.max_attempts,
                resume_run_id=resume_run_id,
                resume_done=resume_done,
                resume_fail=resume_fail,
                headless=bool(args.headless),
                user_data_dir=args.profile_dir,
                max_total_seconds=args.max_total_time,
                rescue_gaps=args.rescue_gaps,
                manual_submit=args.manual_submit,
                quota_mode=bool(getattr(args, "quota", False)),
                fallback_locate=bool(getattr(args, "fallback_locate", False)),
                on_round=remember_run if report else None,
            )
            if alpha_target is not None and not alpha_plan.ready():
                print("[信度] 计划未就绪，无法确认本批次执行完成")
                _exit_with_history_close(history_db, 1)
            if report:
                if history_db is None:
                    _report_reliability(None, dict(WEIGHT_CONFIG))
                elif reported or resume_run_id is not None:
                    _report_reliability(history_db, dict(WEIGHT_CONFIG),
                                        reported[0] if reported else resume_run_id)
                else:
                    print("[信度] 未获得本次批次号，跳过统计")
            total_success += success
            total_fail += fail
    except reverse_fill.ReplayBlocked as exc:
        print(f"[回放] {exc}")
        _exit_with_history_close(history_db, 1)
    except KeyboardInterrupt:
        # v4.2：批次内 Ctrl+C 从 run_batch 原样上抛到这里 —— 与预约等待期同一口径，
        # 非零码退出，别让 cron 以为跑成了。run_batch 的 finally 已写完 history
        # 收尾（status=interrupted），已完成份数 --resume 可续。
        print("\n[中断] 批次被 Ctrl+C 中断 → 非零码退出（已完成的份数在历史里，"
              "--resume 可续传）")
        _exit_with_history_close(history_db, 1)
    finally:
        # v4.5：begin_replay 的对称收尾。CLI 一次性进程本来会随退出带走
        # reverse_fill._session（进程级单例），但显式 end_replay 让 begin/end
        # 成对 —— 未来长驻宿主复用 main 时，上一份问卷的回放会话不会漏进下一批。
        reverse_fill.end_replay()
        alpha_plan.end_session()
    print(f"运行结束 — 成功 {total_success}, 失败 {total_fail}"
          + (f"（共 {len(targets)} 份问卷）" if len(targets) > 1 else ""))

    print_drift_report()

    # ---------- V2：--save-config 保存当前配置模板 ----------
    if args.save_config:
        try:
            from .config_io import save_weight_config
            from .config import WEIGHT_CONFIG as _wc
            meta_out = dict(cfg_meta or {})
            meta_out.setdefault("name", "自动导出模板")
            saved = save_weight_config(args.save_config, dict(_wc), meta_out)
            print(f"[config] 已保存配置模板: {saved}")
        except OSError as e:
            # 建议 5.1：收窄到文件/磁盘 IO 类异常；ValueError/TypeError 等数据契约异常上抛
            print(f"[config] 保存失败: {type(e).__name__}: {e}")
        except Exception as e:
            # 建议 5.3：Ctrl+C/SystemExit 必须上抛
            raise_non_recoverable(e)
            print(f"[config] 保存失败: {type(e).__name__}: {e}")

    # ---------- V2：--stats 打印全库统计 ----------
    if args.stats:
        if history_db is not None:
            try:
                s = history_db.stats_summary()
                print("-" * 60)
                print(f"[history] 累计运行: {s['total_runs']} 次")
                print(f"[history] 累计提交: {s['total_submissions']} 份")
                print(f"[history] 累计成功: {s['total_success']} / 失败: {s['total_fail']}")
                print(f"[history] 累计成功率: {round(s['success_rate'] * 100, 2)}%")
                print("-" * 60)
            except OSError as e:
                # 建议 5.1：磁盘/DB 查询异常降级为打印失败；KeyError/ValueError 等数据契约异常上抛
                print("  " + format_exc_log(e, action="history.stats_summary"))
            except Exception as e:
                # 建议 5.3：Ctrl+C/SystemExit 必须上抛
                raise_non_recoverable(e)
                print("  " + format_exc_log(e, action="history.stats_summary"))
        else:
            print("[history] --stats 需要配合 -H/--history 指定 DB 路径")

    # 失败时以非零码退出，方便脚本判断成功/失败。
    # v4.1 修正：必须用累计值 total_fail —— 此前用的是循环残留变量 fail
    # （每轮 run_batch 覆盖），--url-file 队列里前几批失败、最后一批全成
    # 时退出码是 0，脚本侧误判整批成功。
    _exit_with_history_close(history_db, 0 if total_fail == 0 else 1)


if __name__ == "__main__":
    main()
