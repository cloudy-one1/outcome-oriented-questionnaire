"""v2.0 — 权重配置 JSON 导入/导出模块。

功能：
    save_weight_config(path, cfg, meta)
        保存一份 JSON 配置文件；自动写入 saved_at 时间戳、schema_version。

    load_weight_config(path)
        读取 JSON 文件 → 校验结构 → 转回 int 题号键 → 返回 (cfg_dict, meta_dict)

    apply_weight_config(cfg_dict)
        **热更新** 到 ``src.config.WEIGHT_CONFIG``，GUI 改完立即生效。

    validate_weight_config(cfg) -> list[str]
        结构合法性校验，返回发现的错误/警告列表（空列表 = 完全合法）。

JSON 文件格式（schema 3.0）::

    {
      "schema_version": "3.0",
      "saved_at": "2026-07-04T20:50:00",
      "meta": {
        "name": "预设名称",
        "description": "描述",
        "author": "张三",
        "survey_url": "..."
      },
      "config": {
        "1":  {"type": "single", "weights": [0.2, 0.5, 0.3],
               "anchor": {"title": "您的性别", "signature": "single:2"}},
        "7":  {"type": "multi",  "weights": [0.1, 0.2, ...], "count_options": [2,3]},
        "10": {"type": "scale",  "scale": 5, "weights": [0,0,0,0,1]},
        "12": {"type": "text",   "field": "name"},
        "20": {"type": "matrix_single", "row_weights": {"1": [1,2,3,2,1]}}
      }
    }

``anchor`` 是 v3.0 新增的**可选**字段（``src/anchoring.py``）：题号只是"保存时这道题
在第几格"的遗迹，问卷中间插一题就会让整份预设错位；anchor 让条目按题干 + 结构签名
认领题目。GUI「探测题目 → 另存」会自动写；手写 JSON 不写 = 完全保持 v2.8 行为，
因此 schema 2.0 的老文件照旧可读（只是没有锚点保护）。
"""

from __future__ import annotations

import datetime as _dt
import json
import math
import os
from typing import Any

from . import anchoring
from . import config as _config_module
from .models import QUESTION_TYPE_ALIASES


SCHEMA_VERSION = "3.0"

# v2.0 支持的合法题型（V2.4 整改：从 models.QUESTION_TYPE_ALIASES 派生，
# 与 question_stage / GUI 的别名归一化共用同一份"单一真相"）
_VALID_TYPES = set(QUESTION_TYPE_ALIASES.keys())


# ============================================================================
#  Public API
# ============================================================================
def config_document(cfg: dict[int, dict], meta: dict | None = None) -> dict:
    """Web 下载和本地文件使用同一份格式。"""
    # 2. 把 int 键的 cfg 转成 str 键（JSON 只支持字符串键）
    serializable_cfg: dict[str, Any] = {}
    for qnum, qcfg in cfg.items():
        qnum_int = int(qnum)
        if qnum_int <= 0:
            raise ValueError(f"题号必须为正整数，收到: {qnum!r}")
        if not isinstance(qcfg, dict):
            raise ValueError(f"Q{qnum_int} 配置必须是 dict，收到 {type(qcfg).__name__}")
        serializable_cfg[str(qnum_int)] = qcfg

    # 3. 组装顶层结构
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "saved_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "meta": dict(meta or {}),
        "config": serializable_cfg,
    }

    return payload


def save_weight_config(
    path: str,
    cfg: dict[int, dict],
    meta: dict | None = None,
    pretty: bool = True,
) -> str:
    """保存权重配置 + 元信息到 JSON。

    :return: 实际写入的 JSON 文件绝对路径。
    """
    # 1. 确保父目录存在
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.exists(parent):
        os.makedirs(parent, exist_ok=True)

    payload = config_document(cfg, meta)

    # 4. 写入（UTF-8 不带 BOM，标准 JSON 工具都兼容）
    # v4.2：先写同目录临时文件再 os.replace 原子替换 —— 此前直接截断写，
    # 「另存预设」中途进程被杀/磁盘满会留下半个 JSON，用户已有的配置文件被毁。
    tmp_path = f"{os.path.abspath(path)}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(
            payload,
            f,
            ensure_ascii=False,
            indent=2 if pretty else None,
            separators=None if pretty else (",", ":"),
            sort_keys=True,
        )
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, os.path.abspath(path))
    return os.path.abspath(path)


def load_weight_config(path: str) -> tuple[dict[int, dict], dict]:
    """读取并校验 JSON 配置文件。

    :return: ``(cfg_dict, meta_dict)`` — cfg 的键已转回 ``int``。
    :raises FileNotFoundError: ``path`` 不存在。
    :raises ValueError: JSON 结构非法。
    """
    if not os.path.exists(path):
        raise FileNotFoundError(f"配置文件不存在: {path}")

    with open(path, "r", encoding="utf-8-sig") as f:
        try:
            raw = json.load(f)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 解析失败: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError("JSON 顶层必须是 object（dict）。")

    if "config" not in raw and "questions" not in raw:
        raise ValueError("配置文件缺少 config 或旧版 questions 字段")
    if "questions" in raw and "config" in raw and raw["config"] != raw["questions"]:
        raise ValueError("config 与 questions 内容冲突，请核对文件")
    if "config" not in raw:
        print("[配置] 已兼容读取旧版 Web questions 格式")
    cfg_section = raw.get("config", raw.get("questions"))
    meta = raw.get("meta", {})
    if not isinstance(cfg_section, dict):
        raise ValueError("'config' 字段必须是 object（dict）。")
    if not isinstance(meta, dict):
        raise ValueError("'meta' 字段必须是 object（dict）。")

    # 转回 int 键 + 基础结构预检（含 matrix 题 row_weights 的内层 int 键）
    cfg: dict[int, dict] = {}
    for qnum_str, qcfg in cfg_section.items():
        try:
            qnum_int = int(qnum_str)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"题号键 {qnum_str!r} 不能转成正整数"
            ) from exc
        if qnum_int <= 0:
            raise ValueError(f"题号必须为正整数，收到: {qnum_int}")
        if qnum_int in cfg:
            raise ValueError(f"配置存在重复题号 Q{qnum_int}")
        if not isinstance(qcfg, dict):
            raise ValueError(f"Q{qnum_int} 配置必须是 dict，实际 {type(qcfg).__name__}")

        # 矩阵题（单选/多选）的 row_weights：JSON 里 key 是 str，转回 int
        fixed_cfg: dict = dict(qcfg)
        if (fixed_cfg.get("type") in {"matrix_single", "matrix", "matrix_multi"}
                and "row_weights" in fixed_cfg):
            rw = fixed_cfg["row_weights"]
            if isinstance(rw, dict):
                fixed_rw: dict = {}
                for rk, rv in rw.items():
                    try:
                        rk_int = int(rk)
                    except (TypeError, ValueError):
                        rk_int = rk
                    if rk_int in fixed_rw:
                        raise ValueError(f"Q{qnum_int} 矩阵行号 {rk_int} 重复")
                    fixed_rw[rk_int] = rv
                fixed_cfg["row_weights"] = fixed_rw

        cfg[qnum_int] = fixed_cfg

    return cfg, meta


def apply_weight_config(cfg: dict[int, dict], *, replace: bool = False) -> None:
    """热更新：把 ``cfg`` 应用到 ``src.config.WEIGHT_CONFIG``。

    :param replace: False（默认）合并 —— 已有题号覆盖、新题号新增、
                    ``cfg`` 里没有的题号**保留不删**。
                    True 整体替换 —— 先清空再写入，``cfg`` 就是最终配置。
                    CLI ``--config`` 与续传快照恢复用 True：配置文件/快照是
                    唯一真相，残留的旧题号会让上一份问卷的权重静默生效。
    """
    if replace:
        # v4.2：组装好新 dict 后一次性 update，不再 clear→逐条写 —— 此前的
        # 中间态窗口里（清空完、还没写满），正在读的运行线程会看到残缺配置，
        # 相关题号静默回落等权随机。逐题 get 是原子的，一次性 update 后
        # 新旧键值交替的窗口缩到解释器单条字节码级别。
        rebuilt: dict[int, dict] = {}
        for qnum, qcfg in cfg.items():
            rebuilt[int(qnum)] = dict(qcfg)
        _config_module.WEIGHT_CONFIG.clear()
        _config_module.WEIGHT_CONFIG.update(rebuilt)
        return
    for qnum, qcfg in cfg.items():
        qnum_int = int(qnum)
        _config_module.WEIGHT_CONFIG[qnum_int] = dict(qcfg)


def validate_weight_config(
    cfg: dict,
) -> list[str]:
    """结构合法性校验；返回错误/警告字符串列表，空列表表示合法。

    审查 P2-1 增强校验项：
      - 权重总和必须 > 0（全 0 权重会让等权随机采样退化或抛异常）
      - NaN / Inf 权重值（会让 random.choices 抛 ValueError，但应在配置期就拦截）
      - weights 长度是否匹配 choices 数量（题号配置可能附 choices 元信息）
      - multi 题 count_options 与 count_weights 长度是否一致
      - scale 题 weights 长度是否匹配 scale 范围
      - matrix_single 题 row_weights 每行长度是否匹配 cols 数量
      - count_weights 长度是否匹配 count_options 长度
    """
    errors: list[str] = []

    if not isinstance(cfg, dict):
        errors.append("配置必须是 dict（题号->题配置映射）")
        return errors

    # v4.2：锚点互撞登记 —— 键 = (归一化题干, 结构签名)，值 = 声明它的题号列表
    _anchor_claims: dict[tuple[str, str], list] = {}

    for qnum, qcfg in cfg.items():
        # 1. 题号必须能转成正整数
        try:
            qi = int(qnum)
        except (TypeError, ValueError):
            errors.append(f"题号键 {qnum!r} 非法：必须是正整数")
            continue
        if qi <= 0:
            errors.append(f"Q{qnum!r} 必须为正整数")
            continue

        # 2. 值必须是 dict
        if not isinstance(qcfg, dict):
            errors.append(f"Q{qi} 配置必须是 dict，实际为 {type(qcfg).__name__}")
            continue

        # 3. 必须有 type
        qtype = qcfg.get("type")
        if not qtype or not isinstance(qtype, str):
            errors.append(f"Q{qi} 缺少必填字段 'type'（str）")
            continue

        qtype_lc = qtype.lower()
        if qtype_lc not in _VALID_TYPES:
            errors.append(
                f"Q{qi} 的题型 {qtype!r} 未在 v2.0 支持列表中"
                f"（支持：{', '.join(sorted(_VALID_TYPES))}）"
            )

        # 4. 特定题型的 weights 检查
        needs_weights = {"single", "radio", "multi", "checkbox", "dropdown",
                         "scale", "rating", "nps"}
        if qtype_lc in needs_weights and "weights" in qcfg:
            errors.extend(_validate_weights_array(qi, qcfg, qtype_lc))

        # 5. multi 题：count_options / count_weights 校验
        if qtype_lc in {"multi", "checkbox"}:
            errors.extend(_validate_count_options(qi, qcfg))
            # 5b. v4.2 零权重语义（0 = 绝不选择）：count 候选不得超过非零权重数。
            #     要求选 3 个但只有 2 个非零权重是矛盾配置 —— 运行期只能"少选"
            #     （平台必答校验会拒）或"违背 0"（污染数据），两者都不该被默默接受。
            errors.extend(_validate_count_within_positive(qi, qcfg))

        # 6. scale 题：weights 长度必须匹配 scale 范围
        if qtype_lc in {"scale", "rating", "nps"} and "weights" in qcfg:
            errors.extend(_validate_scale_length(qi, qcfg))

        # 7. matrix（单选/多选）：row_weights 必须是 dict 且每行长度匹配 cols 数量
        if qtype_lc in {"matrix_single", "matrix", "matrix_multi"}:
            errors.extend(_validate_matrix_row_weights(qi, qcfg))

        # 7b. 矩阵多选：每行勾几个的分布（与 multi 的 count_* 同形）
        if qtype_lc == "matrix_multi":
            errors.extend(_validate_count_options(
                qi, qcfg, opts_key="pick_options", wts_key="pick_weights",
            ))
            errors.extend(_validate_pick_within_positive(qi, qcfg))

        # 8. text：field 必须是字符串（如果给的话）
        if qtype_lc in {"text", "input", "textarea", "fillblank"}:
            field = qcfg.get("field")
            if field is not None and not isinstance(field, str):
                errors.append(f"Q{qi} text 型的 field 必须是 str 或 None")

        # 9. v3.0：anchor 可选，但给了就必须是能用来认题的形状
        #    （静默吞掉一个畸形 anchor 等于把这道题退回题号兜底，正是要防的错位）
        if "anchor" in qcfg:
            errors.extend(anchoring.validate_anchor(qcfg["anchor"], f"Q{qi}"))

        # 10. v3.0 排序题：order（固定顺序）与 weights（每项靠前的概率）
        if qtype_lc in {"sort", "ordering", "rank"}:
            errors.extend(_validate_sort_order(qi, qcfg))

        # v4.2：锚点互撞检测 —— 两条锚点认领**同一道题**（归一化题干+结构签名
        # 完全相同）时，运行期按文件序静默首中（anchoring.lookup_weight_entry
        # 的 for 循环），用户看到的与实际生效的可以不同。典型成因是复制一条
        # 配置改权重后忘删旧条目，配置期直接报出来。
        if isinstance(qcfg.get("anchor"), dict):
            anchor = qcfg["anchor"]
            key = (str(anchor.get("title") or "").strip(),
                   str(anchor.get("signature") or "").strip())
            if key != ("", ""):
                owners = _anchor_claims.setdefault(key, [])
                owners.append(qi)

    for (title, sig), owners in _anchor_claims.items():
        if len(owners) > 1:
            errors.append(
                f"锚点互撞：题干「{title}」（{sig}）被 "
                f"Q{'、Q'.join(str(o) for o in owners)} 同时声明 → "
                "运行期只生效文件序第一条，其余是死配置"
            )

    return errors


def _validate_sort_order(qi: int, qcfg: dict) -> list[str]:
    """排序题：``order`` 是 item id 的固定前缀序列，``weights`` 与项数一一对应。"""
    errs: list[str] = []
    order = qcfg.get("order")
    if order is not None:
        if not isinstance(order, (list, tuple)):
            errs.append(
                f"Q{qi} sort 的 'order' 必须是 list/tuple，实际 {type(order).__name__}"
            )
        else:
            if len(order) == 0:
                errs.append(
                    f"Q{qi} sort 的 'order' 是空列表 —— 想随机排序就别写这个键，"
                    f"写空列表通常意味着粘贴时被截断了"
                )
            if len({str(x) for x in order}) != len(order):
                errs.append(f"Q{qi} sort 的 'order' 有重复项，一项不可能占两个位置")
    w = qcfg.get("weights")
    if w is not None and not isinstance(w, (list, tuple)):
        errs.append(f"Q{qi} sort 的 'weights' 必须是 list/tuple")
    return errs


# ============================================================================
#  内部校验子函数（审查 P2-1 拆分，便于单测覆盖各分项）
# ============================================================================
def _is_finite_number(v: Any) -> tuple[bool, float]:
    """尝试把 v 转 float；返回 (是否有限数值, 转换后的值)。

    NaN / Inf / 不能转的 → (False, 0.0)
    """
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return False, 0.0
    if math.isnan(fv) or math.isinf(fv):
        return False, fv
    return True, fv


def _validate_weights_array(qi: int, qcfg: dict, qtype_lc: str) -> list[str]:
    """校验 weights 字段：类型、NaN/Inf、非负、总和 > 0、长度匹配 choices（如有）。"""
    errs: list[str] = []
    w = qcfg["weights"]
    if not isinstance(w, (list, tuple)):
        errs.append(f"Q{qi} 的 'weights' 必须是 list/tuple，实际 {type(w).__name__}")
        return errs

    # 逐项数值 + NaN/Inf + 非负
    finite_vals: list[float] = []
    for i, v in enumerate(w):
        ok, fv = _is_finite_number(v)
        if not ok:
            # 区分 NaN/Inf 和"根本不能转"
            try:
                _ = float(v)
                # 能转但 NaN/Inf
                errs.append(f"Q{qi} 的 weights[{i}]={v!r} 是 NaN 或 Inf，必须为有限数值")
            except (TypeError, ValueError):
                errs.append(f"Q{qi} 的 weights[{i}]={v!r} 不能转成数值")
            continue
        if fv < 0:
            errs.append(f"Q{qi} 的 weights[{i}]={fv} < 0，不能为负数")
        finite_vals.append(fv)

    # 总和必须 > 0（全 0 / 全 NaN 时等权随机会抛 ValueError 或退化为非法分布）
    positive_sum = sum(x for x in finite_vals if x > 0)
    if len(finite_vals) == len(w) and positive_sum <= 0:
        errs.append(
            f"Q{qi} 的 weights 总和 = {positive_sum}，必须 > 0"
            f"（全 0 会让加权采样退化；请至少给一项非零权重，或删除 weights 走等权随机）"
        )

    # 长度匹配 choices（如果配置里附带了 choices 元信息）
    choices = qcfg.get("choices")
    if isinstance(choices, (list, tuple)) and len(choices) > 0:
        if len(w) != len(choices):
            errs.append(
                f"Q{qi} 的 weights 长度 {len(w)} 与 choices 长度 {len(choices)} 不匹配"
                f"（choices 来自探测后的题目结构元信息；权重必须逐项对应每个选项）"
            )

    # multi / dropdown 也应至少有 1 项；scale 跳过长度匹配（在 _validate_scale_length 单独校验）
    return errs


def _validate_count_options(
    qi: int,
    qcfg: dict,
    *,
    opts_key: str = "count_options",
    wts_key: str = "count_weights",
) -> list[str]:
    """「选几个」分布校验：opts_key / wts_key 长度一致性 + 值合法性。

    字段名做成参数是因为矩阵多选用的是同一套语义、不同的键
    （``pick_options`` / ``pick_weights``），复制一份校验迟早一边改一边忘。
    """
    errs: list[str] = []
    co = qcfg.get(opts_key)
    cw = qcfg.get(wts_key)

    if co is None and cw is None:
        return errs  # 都没配 → 走默认均匀分布，合法

    if co is not None and not isinstance(co, (list, tuple)):
        errs.append(f"Q{qi} multi 的 '{opts_key}' 必须是 list/tuple")
        return errs
    if cw is not None and not isinstance(cw, (list, tuple)):
        errs.append(f"Q{qi} multi 的 '{wts_key}' 必须是 list/tuple")
        return errs

    # v4.2 全面审查 P2-11：空候选列表必须在校验期拒绝 —— 此前 [] 顺利通过，
    # 生成器在 random.choice([]) 上炸出裸 IndexError: Cannot choose from an
    # empty sequence，运行到这一题才崩，报错还指不到配置字段。
    if co is not None and len(co) == 0:
        errs.append(
            f"Q{qi} multi 的 '{opts_key}' 是空列表 —— 抽不出任何「选几个」："
            f"请删除 '{opts_key}'（走默认 1~N 均匀分布），或至少给一个 >= 1 的候选值"
        )
    # 只有权重没有候选：对应关系残缺，谈不上「一一对应」，直接拒
    if cw is not None and co is None:
        errs.append(
            f"Q{qi} multi 的 '{wts_key}' 单独出现没有意义："
            f"必须与 '{opts_key}' 成对给出（每个选项数对应一个权重）"
        )

    # count_options 必须都是 >= 1 的正整数
    if co is not None:
        for i, v in enumerate(co):
            ok, fv = _is_finite_number(v)
            if not ok or fv < 1 or int(fv) != fv:
                errs.append(
                    f"Q{qi} multi 的 {opts_key}[{i}]={v!r} 必须是 >= 1 的正整数"
                )

    # count_weights 必须非负且有限
    if cw is not None:
        for i, v in enumerate(cw):
            ok, fv = _is_finite_number(v)
            if not ok:
                errs.append(
                    f"Q{qi} multi 的 {wts_key}[{i}]={v!r} 是 NaN/Inf 或非数值"
                )
                continue
            if fv < 0:
                errs.append(
                    f"Q{qi} multi 的 {wts_key}[{i}]={fv} < 0，不能为负数"
                )

    # 长度必须一致（如果两者都给了）
    if co is not None and cw is not None and len(co) != len(cw):
        errs.append(
            f"Q{qi} multi 的 {opts_key} 长度 {len(co)} 与 {wts_key} 长度 {len(cw)} 不一致"
            f"（每个选项数对应一个权重，必须一一对应）"
        )
    elif co is not None and cw is not None:
        # 总和 > 0
        positive_sum = sum(float(v) for v in cw if _is_finite_number(v)[0] and float(v) > 0)
        if positive_sum <= 0:
            errs.append(
                f"Q{qi} multi 的 {wts_key} 总和 = {positive_sum}，必须 > 0"
            )

    return errs


def _positive_count(weights: Any) -> int | None:
    """权重列表里的非零项个数；列表缺失或自身非法（另行报错）时返回 None 不叠加。"""
    if not isinstance(weights, (list, tuple)) or not weights:
        return None
    pos = 0
    for v in weights:
        ok, fv = _is_finite_number(v)
        if not ok:
            return None
        if fv > 0:
            pos += 1
    return pos


def _validate_count_within_positive(qi: int, qcfg: dict) -> list[str]:
    """v4.2 零权重语义（0 = 绝不选择）：count 候选不得超过非零权重选项数。

    只拦**真实矛盾**：候选 ≤ 选项数、但超过非零权重数 —— 运行期要选 k 个，
    0 权重不能选、凑不满，只能"少选"（平台必答校验拒收整份）或"违背 0"
    （把明确排除的选项塞进答卷），两个出路都不该被默默接受。
    候选**超过选项数**的不拦：旧运行期夹到全选，「全选」语义合法（保持兼容）。
    """
    errs: list[str] = []
    co = qcfg.get("count_options")
    weights = qcfg.get("weights")
    pos = _positive_count(weights)
    if co is None or pos is None or not isinstance(co, (list, tuple)):
        return errs
    # pos 非 None 蕴含 weights 是非空 list/tuple（_positive_count 的契约），
    # 这里显式收窄让类型检查跟上
    n_opts = len(weights) if isinstance(weights, (list, tuple)) else 0
    max_count = max(
        (float(v) for v in co if _is_finite_number(v)[0]),
        default=None,
    )
    if max_count is not None and pos < max_count <= n_opts:
        errs.append(
            f"Q{qi} multi 的 count_options 要求最多选 {int(max_count)} 个，"
            f"但 weights 里只有 {pos} 个非零权重（选项共 {n_opts} 个）—— "
            f"0 = 绝不选择，凑不满 {int(max_count)} 个：把要排除的选项同时从 "
            f"count_options 里去掉，或给足非零权重"
        )
    return errs


def _validate_pick_within_positive(qi: int, qcfg: dict) -> list[str]:
    """矩阵多选版：pick 候选逐行核对非零权重数（各行权重独立）。

    与 multi 同一条 refined 规则：候选 ≤ 行选项数但超过该行非零权重数才拦；
    超过行选项数走旧夹取（全选该行），不拦。
    """
    errs: list[str] = []
    co = qcfg.get("pick_options")
    if co is None or not isinstance(co, (list, tuple)):
        return errs
    max_count = max(
        (float(v) for v in co if _is_finite_number(v)[0]),
        default=None,
    )
    if max_count is None:
        return errs
    rw = qcfg.get("row_weights")
    rows = rw.items() if isinstance(rw, dict) else []
    for rk, rv in rows:
        pos = _positive_count(rv)
        if pos is None or not isinstance(rv, (list, tuple)):
            continue
        if pos < max_count <= len(rv):
            errs.append(
                f"Q{qi} matrix_multi 的 pick_options 最多要选 {int(max_count)} 个，"
                f"但行 {rk!r} 的 row_weights 只有 {pos} 个非零权重"
                f"（行共 {len(rv)} 列；0 = 绝不选择，凑不满）"
            )
    return errs


def _validate_scale_length(qi: int, qcfg: dict) -> list[str]:
    """scale 题：weights 长度必须匹配 scale 范围（1..scale_max）。"""
    errs: list[str] = []
    w = qcfg.get("weights")
    if not isinstance(w, (list, tuple)):
        return errs  # 类型错误已在 _validate_weights_array 报过

    scale_max = qcfg.get("scale")
    if scale_max is None:
        return errs  # 没声明 scale → 跳过长度匹配检查（answering_v2 会用默认 5）

    try:
        smax = int(scale_max)
    except (TypeError, ValueError):
        errs.append(f"Q{qi} scale 的 'scale' 字段必须是整数，实际 {scale_max!r}")
        return errs

    try:
        smin = int(qcfg.get("scale_min", 1))
    except (TypeError, ValueError):
        # v4.2：此前这里裸 int()，"scale_min": "abc"/null 这类外部配置会让
        # 校验器自己抛异常而不是返回错误列表，违反本函数的公开契约
        # （对照上方 scale_max 有完整守卫）。
        errs.append(f"Q{qi} scale 的 'scale_min' 字段必须是整数，"
                    f"实际 {qcfg.get('scale_min')!r}")
        return errs

    expected_len = smax - smin + 1
    if expected_len <= 0:
        errs.append(
            f"Q{qi} scale 范围非法：scale_min={smin} > scale_max={smax}"
        )
        return errs

    if len(w) != expected_len:
        errs.append(
            f"Q{qi} scale 的 weights 长度 {len(w)} 与量表范围 {expected_len}"
            f"（scale_min={smin}..scale_max={smax}）不匹配"
        )

    return errs


def _validate_matrix_row_weights(qi: int, qcfg: dict) -> list[str]:
    """matrix_single 题：row_weights 是 dict 且每行长度匹配 cols 数量。"""
    errs: list[str] = []
    rw = qcfg.get("row_weights")
    if rw is None:
        return errs  # 未配 row_weights → 走等权随机，合法

    if not isinstance(rw, dict):
        errs.append(f"Q{qi} matrix 型的 row_weights 必须是 dict（行号→权重列表）")
        return errs

    cols = qcfg.get("cols")
    expected_col_len: int | None = None
    if isinstance(cols, (list, tuple)) and len(cols) > 0:
        expected_col_len = len(cols)
    elif isinstance(cols, int) and cols > 0:
        expected_col_len = cols

    for rk, rv in rw.items():
        # 行号键应能转成 int（load_weight_config 已转，但直接 dict 可能还是 str）
        try:
            _ = int(rk)
        except (TypeError, ValueError):
            errs.append(f"Q{qi} matrix row_weights 的行号键 {rk!r} 必须能转成整数")

        if not isinstance(rv, (list, tuple)):
            errs.append(
                f"Q{qi} matrix row_weights 行 {rk!r} 的值必须是 list/tuple"
                f"，实际 {type(rv).__name__}"
            )
            continue

        # 逐项 NaN/Inf/非负
        finite_vals: list[float] = []
        for i, v in enumerate(rv):
            ok, fv = _is_finite_number(v)
            if not ok:
                errs.append(
                    f"Q{qi} matrix row_weights 行 {rk!r} 的 weights[{i}]={v!r}"
                    f" 是 NaN/Inf 或非数值"
                )
                continue
            if fv < 0:
                errs.append(
                    f"Q{qi} matrix row_weights 行 {rk!r} 的 weights[{i}]={fv} < 0"
                )
            finite_vals.append(fv)

        # 长度匹配 cols
        if expected_col_len is not None and len(rv) != expected_col_len:
            errs.append(
                f"Q{qi} matrix row_weights 行 {rk!r} 的权重长度 {len(rv)}"
                f" 与 cols 长度 {expected_col_len} 不匹配"
            )

        # 总和 > 0
        positive_sum = sum(x for x in finite_vals if x > 0)
        if len(finite_vals) == len(rv) and positive_sum <= 0:
            errs.append(
                f"Q{qi} matrix row_weights 行 {rk!r} 的权重总和 = {positive_sum}，必须 > 0"
            )

    return errs
