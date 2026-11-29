"""提交确认模块（第一章第 2 条拆分 + 第六章 JS 模块化）。

包含：
    - SubmitOutcome (三态类型别名)
    - SUBMIT_SUCCESS / SUBMIT_FAILED / SUBMIT_UNKNOWN 常量
    - find_and_click_submit
    - _wait_until_submit_effect
"""

from __future__ import annotations

import re
import time
from typing import Any

from ._common import (
    TRANSIENT_DOM_EXCEPTIONS,
    By,
    format_exc_log,
    gaussian_seconds,
    raise_non_recoverable,
)
from ..models import SUBMIT_FAILED, SUBMIT_SUCCESS, SUBMIT_UNKNOWN, SubmitOutcome
from ._scripts import (
    SUBMIT_SELECTORS,
    submit_button_fallback_script,
    submit_redirect_veto_script,
    submit_success_detect_script,
)

#: 跳转 URL 上的验证特征（与 src/verification.py 信号 b 的同一组词根，双处各持一份
#: 是刻意的：verification 看的是问卷页正文，这里看的是提交后的跳转地址）
_REDIRECT_VETO_URL_RE = re.compile(r"verify|captcha|antispam|validate|turing|check-human")


# ============================================================================
#  提交结果三态：成功 / 失败 / 未知（超时）
# ============================================================================
# 定义已上移到 src.models（纯数据层不应反向依赖 selenium 栈），这里再导出以保持
# ``from .interactions.submit import SUBMIT_SUCCESS`` 的既有调用点不变。
__all__ = [
    "SubmitOutcome",
    "SUBMIT_SUCCESS",
    "SUBMIT_FAILED",
    "SUBMIT_UNKNOWN",
    "SELECTORS",
    "find_and_click_submit",
    "_click_submit_button",
    "_wait_until_submit_effect",
]


# ============================================================================
#  提交按钮查找 + 提交后 URL 变化快进
# ============================================================================

# V2.4 整改：选择器单一真相在 _scripts.SUBMIT_SELECTORS（JS 兜底脚本同源派生），
# 这里拷贝一份供 Python 侧 for 循环使用（拷贝避免调用方意外改动影响 JS 生成）。
SELECTORS: list[str] = list(SUBMIT_SELECTORS)


def _click_submit_button(driver: Any) -> bool | None:
    """定位并点击提交按钮。

    ``True``：点击调用正常返回；``False``：能确定没有点击；
    ``None``：点击调用抛错，效果可能已经发生。``None`` 只能交给提交效果等待，
    绝不能换选择器或 JS 再点一次。
    """
    # (a) 先尝试 Selenium 原生定位
    for sel in SELECTORS:
        try:
            btn = driver.find_element(By.CSS_SELECTOR, sel)
        except TRANSIENT_DOM_EXCEPTIONS:
            continue
        except Exception as exc:
            raise_non_recoverable(exc)
            continue
        try:
            driver.execute_script(
                "arguments[0].scrollIntoView({behavior:'instant',block:'center'});",
                btn,
            )
        except TRANSIENT_DOM_EXCEPTIONS:
            continue
        except Exception as exc:
            raise_non_recoverable(exc)
            continue
        time.sleep(gaussian_seconds(0.18, 0.04, 0.08, 0.4))
        try:
            btn.click()
        except TRANSIENT_DOM_EXCEPTIONS as exc:
            raise_non_recoverable(exc)
            print("  " + format_exc_log(
                exc, action="提交按钮点击",
                recovery="点击效果未知，只等待结果，不重试点击",
            ))
            return None
        except Exception as exc:
            raise_non_recoverable(exc)
            print("  " + format_exc_log(
                exc, action="提交按钮点击",
                recovery="点击效果未知，只等待结果，不重试点击",
            ))
            return None
        return True

    # (b) Selenium 定位全部失败 → JS 兜底。脚本把定位与点击放在同一次调用里，
    # 因而 execute_script 抛错时无法证明点击没发生，与原生 click 同样按未知处理。
    try:
        return bool(driver.execute_script(submit_button_fallback_script()))
    except TRANSIENT_DOM_EXCEPTIONS as exc:
        raise_non_recoverable(exc)
        print("  " + format_exc_log(
            exc, action="JS 提交兜底点击",
            recovery="点击效果未知，只等待结果，不重试点击",
        ))
        return None
    except Exception as exc:
        raise_non_recoverable(exc)
        print("  " + format_exc_log(
            exc, action="JS 提交兜底点击",
            recovery="点击效果未知，只等待结果，不重试点击",
        ))
        return None


def _read_body_text(driver: Any) -> str | None:
    """读当前页正文作为成功判定的基线快照；读不到（正在跳转 / 假件无正文）返回 None。"""
    try:
        value = driver.execute_script(
            "return (document.body && document.body.innerText) || '';"
        )
    except TRANSIENT_DOM_EXCEPTIONS:
        return None
    return None if value is None else str(value)


def find_and_click_submit(driver: Any, *, wait_url_change_timeout: float = 6.0) -> SubmitOutcome:
    """查找并点击问卷"提交"按钮；点击后等待 URL 变化。

    - (a) 依次尝试 SELECTORS 中的 CSS 选择器（Selenium 原生定位 + 点击）
    - (b) 全部失败 → JS 兜底（submit_button_fallback_script，第六章模块化）

    三态返回：success / failed / unknown

    v4.2 全面审查 P1-1：点击**之前**先抓一份正文基线 —— "感谢您的参与"这类
    文案可能本来就写在问卷介绍里，成功判定只认"基线里没有、现在有了"的
    转换（见 ``submit_success_detect_script``）。
    """
    baseline_text = _read_body_text(driver)
    clicked = _click_submit_button(driver)
    if clicked is False:
        return SUBMIT_FAILED
    return _wait_until_submit_effect(
        driver, wait_url_change_timeout, baseline_text=baseline_text
    )


# ============================================================================
#  提交效果探测：轮询 URL 变化 / 成功文本
# ============================================================================

def _wait_until_submit_effect(
    driver: Any,
    timeout: float,
    *,
    baseline_text: str | None = None,
) -> SubmitOutcome:
    """点击提交按钮后，检测效果（URL 变化 / 成功提示）。

    返回值三态：
        "success" : URL 变化且未被负向信号否决，或页面**新**出现「提交成功 / 感谢您的参与」
        "unknown" : 等待 timeout 内未观察到任何效果；或跳转被否决（见下）

    v4.2（CODE_REVIEW_v4.0 P2）：URL 变化不再**无条件**判成功 —— 跳到人机验证页 /
    错误页同样是跳转，此前会被记成成功。跳转后先跑一次负向信号探测（captcha 组件
    与错误文案，见 ``submit_redirect_veto_script``）：被否决就继续轮询到超时
    （unknown —— 按钮点过、页面动了，但成不成说不清），不否决才按成功收。
    成功侧刻意不做强信号要求：问卷星支持提交后跳自定义网址，强求成功文案会把
    真成功判成 unknown → 下一轮重复提交，那个代价更大。

    v4.2 全面审查 P1-1：``baseline_text`` 是点击前的正文快照（调用方传入）。
    基线里已有的强文案不再构成成功证据 —— 介绍页写了"感谢您的参与"的问卷，
    判定必须等到真正的提交效果，确认不了就 unknown，绝不拿点击前的旧文案
    冒充提交成功。基线拿不到（None）退回纯文案判据，避免把真成功误伤成
    重复提交。
    """
    try:
        old_url: str | None = driver.current_url
    except TRANSIENT_DOM_EXCEPTIONS:
        # 点击瞬间页面正在跳转，基线 URL 拿不到。不能用 ""/固定值兜底：
        # 那样下一轮 "cur != old_url" 恒真，会把任何跳转（含错误页）误判为提交成功。
        # 这里置 None，等首次能读到 URL 时再补建基线，期间只靠成功文案判定。
        old_url = None
    start = time.perf_counter()
    success_check_js = submit_success_detect_script(baseline_text)
    veto_check_js = submit_redirect_veto_script()
    # 瞬态集合已含 WebDriverException 基类，所以走到 `except Exception` 的几乎只剩
    # KeyError/TypeError 这类纯代码 bug。此前它被 `pass` 无日志吞掉（审查 P2-2 的
    # 同类站点）。控制流刻意不变：仍然轮询到超时、仍然返回 unknown，只是留一次痕
    # —— 每 0.15s 轮一次，不打标记会在 6s 窗口里刷出几十行。
    bug_logged = False
    vetoed = False
    while time.perf_counter() - start < timeout:
        try:
            cur = driver.current_url
            if old_url is None:
                old_url = cur          # 补建基线，后续轮次才能做真实的 URL 变化对比
                continue
            if cur != old_url and not vetoed:
                # 跳转先过负向信号否决：URL 词根 → DOM/文案探测，两级都不命中
                # 才算干净跳转。否决只置位不提前收 —— 成功信号每一轮都还在查，
                # 人在场把验证做完的那条路仍然通向 success。
                reason = "url-verify" if _REDIRECT_VETO_URL_RE.search(cur.lower()) else None
                if not reason:
                    _dom = driver.execute_script(veto_check_js)
                    reason = str(_dom) if _dom else None
                if reason:
                    vetoed = True
                    print(f"  [提交] 跳转后的页面带负向信号（{reason}）→ "
                          "继续观察至超时，按 unknown 保守计败")
            if driver.execute_script(success_check_js):
                return SUBMIT_SUCCESS
            if cur != old_url and not vetoed:
                return SUBMIT_SUCCESS
        except TRANSIENT_DOM_EXCEPTIONS:
            pass
        except Exception as _e:
            raise_non_recoverable(_e)
            if not bug_logged:
                bug_logged = True
                print("  " + format_exc_log(
                    _e, action="提交效果探测",
                    recovery="继续轮询至超时，按 unknown 保守计败",
                ))
        time.sleep(0.15)
    return SUBMIT_UNKNOWN
