# 更新日志

本项目遵循[语义化版本](https://semver.org/lang/zh-CN/)，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [未发布]

### 功能修复

- Web 配置导出统一使用 3.0，兼容旧版 `questions`。新增匹配检查、配置预览和清空确认。
- 续传、新建与取消分开处理。Web 和 CLI 按已消费的尝试次数扣减上限，保留原批次的人工确认要求。
- 严格回放遇到数据缺失或结果未知会停止。历史库升级至 v7，记录批次上限、结束原因、逐行进度、人工核对结论及提交时页面读数。
- 明细 CSV 追加 `final_status` 与 `answer_source`，支持按批次筛选及仅导出明确成功。
- Web 历史页可人工核对待确认的回放行。核对只更新本地记录，保留原判定和核对时间。
- 人工提交时读取可识别的页面值，不可回读时标为未核实。已观察到点击后停止等待，未获确认则记为未知。
- 分页探测区分普通隐藏页和条件分组。维度题缺失、变化或条件未决时停止依赖计划的运行。实测报告按本次批次号查询。

### 提交语义与退出收尾整改（批判式评价落地）

- **分页探测改为 fail-closed**：脚本异常、返回坏 JSON、负数页数或自相矛盾的
  `pages/shown/lastVisible` 不再降级成单页问卷；`advance_to_next_page` 直接判失败，
  杜绝“只答第一页也点提交”。回归覆盖探测异常与三种坏形状。
- **人工提交区分“没点”与“点了没确认”**：等待前安装只读点击/表单提交监听器；
  只有监听器正常、全程没有观察到提交动作时，超时才判 `FAILED`。已点击、页面已变
  但成功信号缺失，或监听器/读数不可信，一律判 `UNKNOWN`，不再打印“平台不留记录”。
  新增真实 DOM E2E：拦住真实提交但保留点击事件，必须得到 `UNKNOWN`。
- **自动提交严格只点一次**：移除点击函数的整段重试；原生 `click()` 与 JS 兜底
  抛错后只等待提交效果，不换选择器再点。定位/滚动阶段仍可安全重试。
- **修复 WebUI 续传 0 次重启**：caller-owned `RunState.attempts_cap=0` 是合法值，
  不再被引擎按“未设置”覆盖；已耗尽尝试的恢复批次不会重新跑整批。
- **统一资源收尾**：CLI 的显式退出统一先关 SQLite 再抛 `SystemExit`；WebUI 入口
  在关库前先 `request_stop()` 并 `wait_for_run()`，避免 worker 与主线程竞争数据库。
- **E2E 点名文件零跳过**：`--require-file` 从“至少一条真跑过”收紧为
  “零 skip / 零 error”，文档、CI 注释与门禁实现同步。

### 依赖瘦身与门禁加严（批判式审查清单的最后两项）

- **numpy 移出核心依赖**：加权无放回抽样并成一条腿 —— utils 的
  `weighted_sample_no_replace` 删掉 `np.random.choice` 快路径，只留纯 stdlib 的
  A-Res（Efraimidis & Spirakis）实现。两条腿分布等价但 RNG 流不同，行为差异只会
  来自"修了一边忘了另一边"（v2.x 真实发生过）；并腿后 `requirements.txt` /
  `pyproject.toml` 双删 `numpy==2.2.4`（test_packaging 的镜像契约钉着两边一致）。
  验证方式：门禁 venv 卸载 numpy 后全量离线套件 1669 项全过 —— 无隐藏依赖。
- **顺手抓到的潜伏 bug**：`src/qr_utils.py` 顶着"可选依赖路径"的名字，却在导入层
  无条件 `import numpy` —— 核心依赖一移除，test_qr_utils 的收集直接炸。numpy 与
  cv2 一起收进可选块（numpy 随 opencv-python 自带，两条判断合一）。
- **ruff 门禁加严**：新增 `E7`（比较类确定性缺陷）/ `W`（空白噪音，--fix 自动）/
  `B`（flake8-bugbear）三组规则，对照审查指出的"门禁话术跑在配置前面"。存量 20 条
  全部清零，其中 B905 逐处定案：等长不变量（身份证校验位、spec×plan、α 转置等）
  显式 `strict=True` —— 行参差从静默算错变成当场报错；刻意错位配对
  （`zip(scored, scored[1:])` 一类）显式 `strict=False` 并注明为什么。
  B023 抓到 test_webui_service 一处循环内 lambda 绑定外层变量的隐患，默认参数绑定修复。
- **pyright basic → standard**：升档实测只暴露 1 条真问题（`log_message` 形参改名
  与基类不兼容覆写），当场修掉。再上一档 strict 实测 **1224 条**，全是 JS↔Python
  边界的 reportUnknown* 系列（探测/答案/配置三大 dict 边界）—— types 化是一次
  专门的类型化战役，不做半吊子开闸，记档于此。


## [4.5.0] - 2026-11-22

### 行为缺陷修复（引擎深审整改）

七处修复各带一条离线回归测试；JS 相关的三处另有真浏览器 E2E 兜底。

- **P0 重复提交第三条路径**（src/pipeline.py）：UNKNOWN 分支收尾的
  ``driver.switch_to.default_content()`` 修复前裸在 try 外 —— 点击已发生、状态未定时，
  一记瞬态 ``WebDriverException`` 会漏给 ``@retry_with_backoff(retry_on=WebDriverException)``
  把这份"也许已被收下"的问卷整份重填重交。现与成功分支同一套护栏（吞瞬态、
  非 Ctrl+C/SystemExit 不上抛）。FAILED 分支刻意不改：服务端明确拒收后重跑是
  设计语义。回归：``test_unknown_path_reset_failure_does_not_propagate`` 与
  端到端夹逼 ``test_unknown_path_reset_failure_does_not_retrigger_submission``
  （重跑会在 find_and_click_submit 上现形）。
- **JS 拼接两处隐患**：``verification.py`` 的关键词数组从 ``str(list())`` 换成
  ``json.dumps``（Python repr 遇引号/反斜杠即非法 JS）；page_loader（2 处）、
  page_nav、question_stage（各 1 处）的 ``querySelectorAll('{selector}')`` 裸内插
  全部改走 ``json.dumps``。源码层由
  ``test_no_bare_selector_interpolation_into_js_single_quotes`` 堵住整类写法回潮。
- **回执诚实**（src/pipeline_stages/question_stage.py）：批量点击的瞬态降级路径
  此前先置 ``is_ok=True`` 再逐个补点 —— ``answer_values`` 为空时一次都不写却回执
  成功。改为 ``is_ok = bool(answer_values)``，没有可补写的内容就不声称成功。
  （深审报告曾同场指出"回放空列表被 falsy 吞掉违背回放契约"——经对账
  ``encode_cell`` 的契约明写"空格/解析不出 → None → 该题交回随机"，该项**撤回**，
  不改。）
- **stealth 降级留痕**（src/browser/driver_factory.py）：``setExtraHTTPHeaders`` 与
  ``setUserAgentOverride`` 两步失败修复前被 ``except: pass`` 静默吞掉 —— v4.4
  "stealth 从未生效过"事故走的正是这类无痕迹通道。降级语义不变，但现在各留一行
  ``[stealth]`` 前缀的日志（回归：``test_stealth_cdp_degradation_is_visible_not_silent``）。
- **end_replay 接线**（src/cli.py）：``--replay-file`` 的会话收尾此前全仓库零调用，
  ``begin_replay`` 开启的进程级单例永不清理。main 的批次循环补 ``finally:
  reverse_fill.end_replay()``，begin/end 成对。
- **杂项**：``config.py`` 的 ``SUBMISSION_MAX_ATTEMPTS`` 注释与值对齐（值 2 =
  首次 + 1 次重试，不是"重试 2 次"）；cli.py 四处函数内 ``import time as _t*``
  别名收敛到顶层导入；``_common.py`` 的 ``__all__`` 不再导出 ``"time"`` 模块本身
  （连带移除失用的 ``import time``）；根目录遗留的 ``t1.log`` 已删。

### 死代码清理与语义可见化（引擎深审第二档）

删除前逐个 grep 验证过"零生产调用"；一条深审指控经对账**撤回**（见上一节回放项）。

- **models.py 4 个题型 dataclass 删除**（QuestionData / AnswerData / SubmitResult /
  WeightConfigEntry，约 250 行）：v2.3 引入打算替换 dict 链路，v2.6 评估不采纳后
  以"契约文档"名义空挂 9 个版本、零生产调用（生产引用全部是 models 内部自指与
  docstring 提及）。死代码不该用文档身份续命，往返测试随删；留下的
  QuestionType / SubmitOutcome / RunState 都在生产链路上。
- **src/interaction.py 兼容层删除**：v2.3 为旧调用方保留的 re-export 壳，现全仓库
  只有测试在 import —— 测试改走 ``src.interactions``（包 __init__ 的公开符号集
  原样保留），壳退役。
- **dialogs.py 只留活的部分**：``popup_confirm`` 与文件选择器一族
  （``pick_open_path`` / ``pick_save_path`` 等）随 GUI 退役后零生产调用，删除；
  提示三件套（popup_info/warning/error）是 qr_utils 与 webui 的活路径，保留。
- **utils.py** ``equal_sample_no_replace`` 删除（全仓库零引用；模块头那句
  "answering_v2 与等权分支共用这一份实现"一并修正——共用的是
  ``weighted_sample_no_replace``，等权分支走它内部的 A-Res 兜底）。
- **``click_after_pause`` + ``CLICK_AFTER_*`` 删除**：唯一生产消费者随 GUI 退役。
- **锚点未命中提示按批次去重**（src/anchoring.py + cli.run_batch 复位块）：
  ``_REPORTED`` 此前是进程级集合，webui 第二批次的失配会被第一批压住 ——
  等于静默降级成等权还没人知道。``reset_reported_anchors`` 从"仅测试用"升级为
  批次复位块的一员，与 distribution/quota/reverse_fill/alpha_plan 同一待遇。
  回归：``test_reset_reported_anchors_reopens_dedup_window`` 与批次接线 spy 测试。
- **配额账本的 UNKNOWN 缺口收尾播报**（cli.run_batch finally）：UNKNOWN 不占配额
  是 quota.py 的成文语义，但"服务端可能已收卷而账本不知道"此前只活在注释里。
  修语义（unknown 记账）会在另一头失守（没收下的份占掉名额），选择收尾报告
  播报：unknown_count > 0 时打一行账本边界说明。
  回归：``test_quota_closing_report_flags_unknown_ledger_gap``。

净变化：-约 700 行死代码与死测试；覆盖率 92.8% 不降反稳（删掉的分母与分子同量）。

### 定位改写与结构拆分（对照批判式审查的三条主线整改）

行为语义不变，全部既有离线测试通过；两处结构整改各带一条新的离线防线。

- **README 定位改写**：第一句从"批量填写与提交工具"改为它实际是的东西——批量假答卷
  制造工具。新增「先说清楚：这是什么」一节，写明三件事：它做的是数据造假；**测试全绿
  ≠ 工具能用**（全套门禁只对着仓库自编的 mock 页面与替身对象运行，真实平台改版或风控
  升级不会有任何一条门禁变红）；深水区三项（`--alpha-target` / `--quota` /
  `--replay-file`）只适用于自有或已获授权的测试问卷。免责声明同步改写，
  pyproject description 对齐。
- **detect_questions 拆注册表**（src/detection.py）：`detect_questions` 里约 500 行的
  内联 JS 按 9 个识别段拆成模块级常量 + `_DETECTION_PASSES` 注册表，函数本体只剩
  "拼装 + 执行 + 解析"。**顺序即语义**（矩阵量表只从 scale 手里抢、多空填空只从
  scale/text 手里抢）写进注释，并由新测试
  `test_detection_pass_registry_order_is_semantic` 钉住；组合后的整段脚本进
  `node --check` 门禁（`test_detect_questions_composed_script_is_syntactically_valid_js`）
  —— 拆分拼错了离线就能红，不用等 E2E。
- **cli.py 三拆**：参数层拆到 `src/cli_args.py`（argparse 参数表 / 类型校验 /
  `_sleep_until` 预约等待），报告层拆到 `src/cli_report.py`（实测 Cronbach α 报告与
  投递分布摘要），批次编排（`run_batch` / `_run_batch_inner` / `main`）留在 cli.py。
  移出的符号在 `src.cli` 以原名再导出——tests 对 `cli._sleep_until` /
  `cli._report_reliability` 的打桩、`run_cli.py` 与 pyproject entry point 的
  `src.cli:main` 不因搬家而变。cli.py 从约 1,450 行降到约 1,110 行，
  参数与报告各自有了可单独阅读的家。

## [4.4.0] - 2026-11-08

### 新增（stealth 对照 Scrapling 审计补强 —— 修复整层死代码等 16 项）

对照 [D4Vinci/Scrapling](https://github.com/D4Vinci/Scrapling)（BSD-3）两代 stealth
实现逐文件审计 `driver_factory_stealth.py` / `driver_factory.py` / `config.py`，
16 项处置，完整对照表与明确不做项见 `docs/stealth_audit.md`：

- **P0 整层死代码**：permissions 静态表里 `background-sync` / `idle-detection` /
  `window-management` 三个带连字符的键没加引号 → 整段 stealth JS 是 SyntaxError，
  而 CDP `addScriptToEvaluateOnNewDocument` 对解析失败静默不执行 —— **v4.4 之前
  390 行指纹伪装 JS 从未生效过**，问卷星没拦住靠的只是浏览器级参数。三键加引号，
  并补两道门禁：生成 JS 过 `node --check`（语法死代码门禁）+ 经 driver factory
  真启动的探针页 E2E（20+ 项指纹逐项断言）。
- **P0 真 bug**：`$cdc_` / `$wdc_` 前缀漏扫（`indexOf==0` 永远扫不到 `$` 开头的
  经典 chromedriver 变量）；`HW_PRESETS` deviceMemory 钳 ≤8（规范上限 8，报 16
  自曝）；connection rtt/downlink 改为每文档加载算一次（连读两次值会变 = 机器人
  特征）；acceptLanguage 两处同源收口；wow64 从 UA 推导；两处 doc/code 漂移修正。
- **P1 形态加固**：`__nativeLike` 登记表堵匿名 getter 的 toString 源码穿透；
  plugins 重写为 5 个 PDF 插件 + Plugin/PluginArray 真原型链；伪造属性 configurable
  对齐真实浏览器（webdriver 例外保持锁死）；PermissionStatus 真原型构造；
  Notification.permission 与静态表联动；Intl 时区与 getTimezoneOffset -480 对齐；
  WebGL1/2 + 真实 context 的 getParameter 双面拦截；pdfViewerEnabled 补齐。
- **P2 参数层**（对照 Scrapling STEALTH_ARGS，三路径接入）：
  `--disable-ipc-flooding-protection`、`--force-color-profile=srgb`、
  `--blink-settings` 指针声明、`--fingerprinting-canvas-image-data-noise`
  （原生 canvas 噪声，无 JS hook 可检）。

### 新增（选择器降级定位层 —— 主选择器失配时按题干/属性锚点重定位）

借鉴 Scrapling 的"元素自动重定位"思想，应对平台改版导致精确 id/name 定位失配：

- 主交互脚本失配时二次尝试 `div[topic]` 属性锚点 → 题干文本锚点重定位再作答一次；
  容器内控件数与探测 choices 数对不上**宁可放弃不猜点**（错选是收不回来的真实回收）。
- 事件链提取为 `_scripts.interaction_chain_helper_script`，主点击/填空脚本与
  relocated 脚本共用同一份（同源原则；"找不到就 return false"的原子回执契约不变）。
- 覆盖单选 / 多选 / 单框填空 / 选项自带填空；多空填空不接（槽名丢了说明探测层已失配）。
- **默认关**，`--fallback-locate` 开启；CLI / webui（新增勾选框 + 启动一刻冻结）
  全链路透传；重定位成功打 `[relocate] Q{n}` 诊断行（属性锚点 / 题干锚点）。
- 验收：`mock_wjx_shifted.html`（模拟改版：控件 id/name 漂移、容器换已知模板形态、
  topic/题干保留）真浏览器 E2E 证明开启后全链路提交成功、关闭后失配题照旧落空
  （降级层没有暗中常开）；题干腿 / 数量守恒各有独立用例；离线接线契约
  `test_fallback_locate.py`（失败路径才付费、回执不放松、分发器透传三断言）；
  relocated builders 进 JS 语法矩阵（`node --check`）。

## [4.3.1] - 2026-11-01

### 修复（独立复审 —— 成功判定祖先链可见性、续传配额差一）

外部复审在真卷结构上仍复现两项，逐条修复：

- **P1 未提交也报成功**：v4.2.1 的"无可见作答控件"证据只查 input 本身 ——
  真卷把原生 radio 藏起来、样式化容器渲染，input 永远不可见 → 基线含
  感谢语的问卷**没交也判成功**。改为沿祖先链（至多 5 层、body/html 排除）
  找可见容器：没交 → 容器在 → False；交出去（题区移除）→ True。
  e2e 新增真卷形态两态断言（隐藏 input + 样式化 label）。
- **P1 续跑破坏比例**：`rebuild_consumed` 把落库的选项 **value**（1..n）
  直接当账本的 **0-based 下标**扣 —— 整条账错一位，目标 2:2 的题续跑后
  实际 3:1（多选同病）。活路径无此问题（`_distribution_picks` 换算正确，
  引擎级测试与 100 份批量均验证），仅续跑路径错。修正：下标 = value - 1
  （与活路径同语义；0/负值防护性跳过），测试夹具全量更新为真实落库约定，
  并新增复审场景回归（2:2 目标 + 1 份历史 → 续跑交付恰好 [1,2]）。

影响面：昨天的 100 份批量为全新批次（无续传），对账逐项精确，不受续传
差一影响；两项均为前瞻性修复，已产出的数据无需返工。

## [4.3.0] - 2026-10-30

### 新增（B2 多选入选率校准 —— 配额模式下多选权重升级为"目标入选率"）

2026-10-30 立项，推翻 v4.2.0 的 B1 选择（多选维持相对频率）。**仅 `--quota`
配额模式下生效**，默认模式的多选行为不变：

- **多选的权重 = 目标入选率**：引擎校准逐份勾选（每份勾剩余边际配额最大的
  k 个、平局随机），使各选项实际入选率 ∝ 权重且**逐项精确** —— `8,1,1` 选 2
  → 选项 1 出现在 100% 的成功答卷、选项 2/3 各 50%（此前相对频率语义下是
  97.7% / 51% / 51% 的近似）。
- **分配算法**：rate_i = min(1, k·w_i/Σw)（夹 100%，差额在未封顶项间按权重
  水位重分配，Σrate 恒 = k），q_i = N·rate_i 最大余数法取整；贪心"剩余最大
  优先"的可行性有结构保证（Σ剩余 = k×剩余成功份数），永不卡死。
- **约束**：`count_options` 必须固定为单一值 —— k 随卷漂移时"入选率"没有
  定义，未固定的题回落相对频率（B1）并按题告警一次；矩阵多选/量表维持
  相对频率（B1 边界保留）。
- 0 = 绝不选择、失败不占配额（C1）、续传重建（多选勾选明细进暂记账）、
  收尾 `[配额]` 报告（区分多选校准账）全部沿用既有机制。

## [4.2.1] - 2026-10-30

### 修复（4.2.0 独立审查 —— 两项 P1 四项 P2/P3 处置，两项驳回有理由）

对 v4.2.0 新增代码（quota / 采样器 / 成功判定 / 心跳 / 校验 / 接线）的独立
对抗性审查，10 项发现逐条三危处置：

- **P1 量表/矩阵被配额误伤**：`quota_eligible` 硬编给了所有调用方 —— 开
  `--quota` 后量表分值被配额钉死（与拍板口径 B1 相反）、矩阵留幽灵账本
  每批刷"未兑完"假报告。上移到 single/dropdown 调用点，其余路径回归 B1。
- **P1 基线判定废掉真成功**：引言含"感谢您的参与"的问卷，完成页 URL 不变、
  无成功容器 → 真成功被永判 unknown，人工提交会把"人明明点了"判成没交。
  基线含强文案时增加第二条证据：**页面上已无可见作答控件**（交出去的
  完成页不留控件；没交时控件还在）—— 假成功防线不松，真成功证据找回。
- **P2 不变量失守可见化**：账本提前全满而成功数未达标（点击未落地/平台
  跳题）大声告警（每批一次）；收尾 `[配额]` 报告区分"尝试上限先到"与
  "已达目标但部分成功答卷缺席"。
- **P3 配额矛盾判定收窄**：count 超过**选项数**不拦（旧夹取 = 全选语义），
  只拦"≤选项数但 > 非零权重数"的真实矛盾，文案带选项总数。
- **P3 webui 合并键归属按题型细分**：排序配置同带 weights+order 时不再
  静默丢 order，保留并告警（表格只能表达其一，改顺序走 --config）。
- **P3 `--quota × --replay-file` 互斥**（退出码 2）。
- **P3 排序旧布局兜底**：题号锚定不到容器时顺着本题隐藏输入爬回所属列表
  （name=qN 题号自限不跨题）—— P1-6 的"宁失败不点错题"不放松。
- **心跳**：record_answer 的 IntegrityError 兜底路径与主路径同权刷新。

驳回 2 项（理由入档）：启动时写心跳（60 分钟无落库的批次功能上已等同死）；
全零权重整体降级等权（选不出任何项会让多选整题不可答，config.md 已写明）。

## [4.2.0] - 2026-10-29

### 新增（--quota 配额调度 —— 自定义比例从概率收敛升级为记账精确）

按全面审查报告的专项结论与设计稿
`docs/design/DESIGN_quota_scheduling.md` 拍板的推荐组合（A1 总量精确配额 +
B1 多选维持相对频率 + C1 按明确成功兑现）实现，**默认关**：

- **`--quota`（CLI）**：单选/下拉**恰好**按配置比例兑现到整批成功份数上 ——
  100 份 → 10/30/50/10 各恰好。每份生成时只在**未满配额**的选项里按配置权重
  抽（相对频率不变），每份成功扣一格；Σ剩余配额 = 剩余成功份数是结构不变量，
  收敛由扣账保证，不再依赖大数定律。
- **failed / UNKNOWN 不占配额**：失败的尝试不消耗份额，重投继续填未满的格
  （「有效答卷比例」语义）—— 因此 `--quota` 隐含 `--target-success`，
  `-n` 解释为目标成功份数。
- **断点续传兼容**：续传时按历史库逐份成败（`submissions` 表）与逐题明细
  （`answers` 表）重建已消耗配额，不重不漏；改过权重后续传导致历史消耗
  超出当前配额时夹 0 并大声说明。
- **收尾报告**：批次结束打印 `[配额]` 兑现情况 —— 未填满的题逐项报"差几份"
  （尝试上限先到时必有缺口，不静默）。
- **边界**：多选/矩阵/排序/量表不走配额（多选的边际配额存在不可行布局，
  维持相对频率语义）；与 `--drift-correct`、`--alpha-target` 互斥
  （退出码 2）。Web 控制台的「🎯 配额调度」开关同一引擎参数
  （隐含 target-success；Web 端没有 drift/alpha 开关，互斥结构性不存在）。

### 修复（全面审查 20261028 —— 12 项，P1×8 + P2×4）

针对 `data/full_review_20261028/全面审查报告.md` 的逐项修复；实施记录见同目录
`修复实施记录.md`。本轮没有发起任何线上提交。

- **问卷正文里的感谢语不再被当成提交成功（P1-1）**：成功判定带**正文基线** ——
  「提交成功 / 感谢您的参与」必须是提交后**新出现**的文案才算证据，介绍页本来就
  写着感谢语的问卷，没人点提交就等满超时、老实判 failed（旧版 0 秒"成功"）；
  专用成功容器加可见性检查，隐藏的模板节点不再算数。人工提交与自动提交同判据。
- **同一会话只能启动一个批次（P1-2）**：`start_run` 非阻塞抢启动锁，把"检查
  running → 占用状态"之间的准备段变成原子 —— 并发双击/双请求此前能起两个
  批次执行器争用服务状态，第二个请求现在直接拒绝并留 WARN。
- **运行中的批次不再被配置导入穿透（P1-3）**：生成器/计划/锚定报告改读
  **批次启动时的配置快照**（深拷贝冻结），运行中的热更新只动全局、碰不到在跑
  的批次；同时服务端在运行中**直接拒绝导入配置**（界面同步禁用导入按钮）——
  一批答案混用两份配置、快照与实际生成对不上的口子关掉了。
- **导入的高级配置启动后仍然生效（P1-4）**：校验通过的完整结构化配置留在
  服务层，启动重建时按题号合并 —— `count_options` / `count_weights` /
  `pick_*` / `dimension` 这类表格第 4 列表达不了的字段不再在"导入成功"之后
  静默丢失；排序题的固定顺序补渲染回表格。用户清空的格子以表格为准。
- **量表 / 排序后备定位钉死目标题（P1-5、P1-6）**：后备路径不再全文档 /
  parentNode 找"长得像的控件" —— 同页两道评分题时点错题、重排串到别的题的
  路径关闭；排序重排后逐节点核验 DOM 顺序、隐藏提交值回读比对，对不上就报失败。
- **历史库按心跳判失活，长任务不再被误杀（P1-7）**：`runs` 新增
  `heartbeat_at`（schema v4，自动迁移），逐题/逐份落库即刷新；
  `reap_stale_runs` 改按"最后一次落库多老"判定孤儿批次 —— 此前跑满 61 分钟、
  仍持有连接且已记下成功的活批次会被另一入口的启动清理判成 failed，进度失去
  续跑入口。
- **Docker 镜像不再整棵复制构建目录（P1-8）**：`COPY . ./` 改为源码白名单，
  `configs/` 本地预设、根目录 `history.db`、导出 CSV 这类 .gitignore 承认的
  私密产物在结构上进不了镜像；`.dockerignore` 补齐同类规则作第二道防线，
  docker-smoke 新增"镜像清单不得含私密数据"校验。
- **矩阵题缺行必须报失败（P2-9）**：逐请求值记账，整题成功 = 每行全部到账 ——
  页面缺行时不再"报了成功、实际答了一半"。
- **普通提示弹窗不再误判为验证码（P2-10）**：`.layui-layer` 通用弹窗壳从
  验证信号里移除，只认厂商专有控件与 captcha iframe —— "请认真填写"这类
  提示弹窗不再触发 120 秒人工等待。
- **空 count_options 在校验期拒绝（P2-11）**：空候选、孤儿 `count_weights`
  （矩阵多选 `pick_*` 同套守卫）直接报错并指名到字段；绕过校验的输入在生成器
  侧抛可读的 `ValueError`，不再是裸 IndexError。
- **多选题 0 权重 = 绝不选择（P2-11 的语义收口）**：旧实现在正权重不足 k 个时
  给零权重 1e-12 的兜底以"凑满数量"—— 权重 `[1,0,0]` 配「固定选 2」时，
  被明确排除的选项 1000 次里被静默补选 1000 次。现在合法权重里的 0 任何情况
  下不进抽样池；`count_options` / `pick_options` 要求的个数超过非零权重数是
  **矛盾配置**，加载期直接拒绝；未过校验的兜底宁可少选（交由平台必答校验
  判失败）并大声说明，不交违背 0 的"成功"答卷。全 0 等非法权重照旧整体降级
  等权，口径与 `sanitize_weights` 同一把尺子。
- **配额调度的口径定义稿（未实施）**：`docs/design/DESIGN_quota_scheduling.md`
  把"严格批量比例 / 多选入选率 / 分母口径"整理成三个待拍板的决策项
  （推荐组合：总量精确配额 + 维持相对频率 + 按明确成功兑现，默认关）——
  按审查报告要求，先定义口径再谈实现。
- **信度报告默认只统计明确成功的提交（P2-12）**：`--report-alpha` 按
  `submissions` 逐份成败过滤，failed / unknown / 无状态的尝试不再混进 n ——
  "3 份尝试"不会被读成"3 份成功答卷"；排除明细与口径声明随报告打印，
  历史缺状态的份数明确标注、不补成成功。

### 修复（Web 控制台界面适配 —— 真浏览器实测后收口）

- **≤900px 单列下整页横向溢出**：`grid-template-columns: 1fr` 的隐含下限是内容的
  min-content，设置卡几件控件叠起来把轨道顶到 ~484px，横向滚动条出现在 main 里，
  390px 视口下「停止」按钮整个滚出去。改 `minmax(0, 1fr)` + 控制条/顶栏换行；
  单列时卡片回自然高度、滚动交给 main —— 此前设置卡被 flex 压成内部滚动、
  拦腰截断，权重表只剩一条缝。
- **文件按钮的键盘焦点完全不可见**：「导入配置」「二维码导入」的本体 input 是
  `opacity: 0`，`:focus-visible` 的焦点圈画在它身上永远画不出来。新增
  `.file-btn:has(input:focus-visible)` 把圈画到 label 上，与复选框的 `+ span`
  规则同一口径（只认键盘焦点，点击不亮）。
- **终端行号/时间戳对比度只有 2.6:1**：违反"文字过 WCAG AA"这条立身规则
  （`DESIGN_motion_primitives.md` G5），提到与 terminal-title 同档的 5.3:1。
- **权重表滚动时表头跟着滚走**：长问卷编辑到第几十行就不知道自己在填哪一列。
  滚动收进 `.table` 自身、表头 `sticky` 贴自己的滚动视口 —— 不粘在带 14px
  内边距的 card-body 上，否则行会从表头上方的缝隙里穿出去。两张历史表同享。
- **表格逐行入场的"隐形依赖"**：基态 `opacity: 0` + `forwards` 落终态 —— 动画
  一旦被后台标签页节流或吞掉（真浏览器复验时实际抓到一次），整张表**永久隐形**。
  改成基态可见、keyframes 带 `from` 初态、`backwards` 补足错峰延迟期：
  宁可丢动画，不能丢内容。
- **`prefers-reduced-motion` 只在加载时读一次**：长跑动辄几小时，中途切系统偏好
  界面不跟。app.js 挂 matchMedia `change` 监听（含旧版 `addListener` 回退），
  CSS 兜底不变。
- **杂项加固**：钉 `color-scheme: light`，防系统深色模式把 select/checkbox/
  dialog 拖进 UA 暗色皮肤；`height: 100dvh` 回退移动端动态工具栏；隐藏与自定义
  ± 按钮重复的原生 number 旋钮；步进按钮 28→32px（本就过 24px 的 AA 线，
  往触控 44 的方向挪一步）；进度读数「0.0% 0/0」加间距。

### 修复（CODE_REVIEW_v4.0 剩余 P3 的第三批）

- **历史导出的 10000 上限与 N+1 查询**：`history_export` 此前写死
  `query_runs(limit=10000)` —— 批次过万的老库导出**静默缺行**；明细则按 runs
  逐批 `query_answers`，万级批次等于万次查询。`history` 新增
  `export_runs` / `export_answers`（无 LIMIT 的整库读取，界面分页仍走带钳制的
  `query_runs`），服务层两条查询 + 按内存分组，CSV 行序与逐批版逐位一致。
  连带翻转一条容错语义：单条查询后"某一批明细读不动就跳过"不再存在 —— 读不动
  就是整份导出失败、走统一报错，比静默缺行诚实（测试随语义更新）。
- **`restore_idle_status` 的 check-then-act 竞窗**：检查"没在跑"与写入状态原先
  分两次加锁，探测收尾（`driver.quit()` 要一两秒）可以恰好在窗口内撞上一次
  `start_run`，把「运行中...」盖回「就绪」直到下一帧事件。检查与写入收进同一把锁。
- **POST 体读取无 socket 超时**：声明了 Content-Length 却迟迟不发字节的客户端
  （本机进程卡死、半开连接）会把处理线程永远占住。读体挂 30s 超时（只罩这一次
  读取，SSE 长连接不在此路），超时回 408 并关连接 —— 读了一半的 body 无法与
  下一个请求区分。
- **pyrightconfig 的"零豁免"叙事与现存 3 条 `# type: ignore` 并存且互不引用**：
  注释改准 —— 没有 baseline 豁免（整类关闸），仅存的是 3 条带错误码的**点位级**
  注记，且 `reportUnnecessaryTypeIgnoreComment` 会把失效条目判错，它们不构成
  baseline，也别当先例敞新口子。
- **app.js 的 `els.table` 缓存后零使用**：从缓存清单移除（DOM 节点与 `.table`
  样式类不受影响）。

### 修复（CODE_REVIEW_v4.0 剩余 P3 的第二批）

- **坏配置的两个入口结论相反**：`validate_weight_config` 返回的列表里全部是错误级
  条目（结构非法 / 全零权重 / NaN / 长度不匹配），没有纯劝告类。CLI 对同一份配置
  硬退 2，Web 控制台却逐条 WARN 后**照常载入** —— 而启动期 `auto_load_default_config`
  走的正是这条路，坏掉的默认配置会静默生效。现同判据拒绝载入、现有配置一字不动
  （抛 `ValidationError` → api 层翻 400；启动期的自动载入自带 try/except，不拦启动）。
- **`import_qr` 无忙互斥**：`begin_command` 只做标记不拦人，两次快速导入会并发解码、
  并发 `set_field("url")`，谁后到谁说了算。补上与 `detect_questions` 同一条
  `is_busy` 早退守卫。
- **SSE 并发上限的检查-订阅竞态**：`_serve_events` 先查 `client_count` 再
  `subscribe`，两个页面同时刷新可以双双过检，上限短暂超 1~2 个 —— 恰是这个
  检查想防的事。`Broadcaster` 上锁并新增原子的 `subscribe_capped`（检查与登记在
  同一次加锁里完成），publish / 退订 / 计数同步走锁。
- **注解脚本 `counts()` 把 error 算成 ran**：fixture 在 setup 就炸的用例根本没进到
  被测代码。`ran` 现在只数真正跑到 call 阶段的；error / failure 个数在 notice 里
  本来就单列，不受影响。
- **验证码等待的探测失败提示逐轮刷屏**：页面跳转中探测可能连续多轮失败，每 2s 一行
  会把 120s 等待刷成 60 行，把"人在拉滑块"从日志里埋掉。改与"仍在等待"共用同一条
  进度行、同一个 10s 节奏；判定语义不变 —— None 仍然绝不判成已通过。
- **webui 两处模块 docstring 仍把已删除的 Tk 宿主写成现在时对照物** —— 改成
  "迁移时的设计依据，该宿主 v4.0 已删除"。其余几十处 Tk 引用是历史出处性质
  （"当时为了 X 才这样"），语义成立，保留。

### 修复（CODE_REVIEW_v4.0 剩余 P3 的第一批）

- **webui `format_weights_for_entry`**：`row_weights` 的键域有两种 —— GUI/JSON 写的
  行号（`"1"`、`2`）与矩阵量表探测记下的提交槽名（`"q3_0"`）。两种键混在一份配置里时
  `sorted()` 拿 int 对 str 互比 → TypeError，整张权重表的渲染死在这一格。现按
  「数字键在前按数值、槽名键在后按字典序」排 —— 排序只是为了显示稳定，两种形状都认。
- **历史页「interrupted」状态字没有配色**（`styles.css` 只写了 finished/failed/running
  三个类，而历史行的类名是 `st-<status>` 动态拼的）。补 `.st-interrupted`：同样的
  warn 色、不加粗 —— 中断比失败轻（`--resume` 能接着跑）、比在跑重（要人来决定）。
- **`e2e_gate` 感知 junit 的 `<error>`**：报错中断的用例此前被算成 ran，"在真浏览器里
  跑过"的门禁会被一批起不来的用例糊弄过去。CI 现在用 `&&` 串接、pytest 非 0 时进不了
  本脚本，但脚本独立复跑报告时也要守同一语义 —— suite 级 `errors` 与逐用例
  `<error>` 都不再算 ran，`--require-file` 的判词同步区分 skip 与 error。
- **`coverage_doc` 退出码契约**：`docs/coverage.md` 或缺口清单被删此前以裸
  FileNotFoundError 退出 —— 未捕获异常的退出码是 1，与"口径漂移"同码，CI 分不清是
  有人手改了数字还是文件没了。两者现都走 `usage_fail` 退 2；报错路径自己的
  `relative_to` 也不再对外部路径抛 ValueError。
- **`ruff.toml` 清死配置**：E402 未启用，`per-file-ignores` 的 E402 豁免与
  `line-length`（没有 E501 也没有 formatter，无执行者）都只是看起来在管事。
  测试文件里约百处 `# noqa: E402` 对 ruff 同样无效，但它们标记的是"先塞 sys.path
  再 import"这个刻意动作本身 —— 留给人看，不清。
- **`ci.yml` 加 concurrency 组**：同分支新推送取消在途旧跑（Windows runner 起一次
  要几分钟，连推几个修复时旧结果只剩占队列的意义）。

### 修复（CI：docker-smoke 的「Import smoke」连红四周）

- 周一定时门禁自 2026-09-28 起每周都红在 Import smoke，而 Build 与 `--help` 两步都绿。
  下载失败日志核对，报错是 **`IndentationError: unexpected indent`** —— 原因不在镜像也不在代码：
  YAML 的 `>` 折叠标量对**更缩进**的续行保留换行与缩进，步骤里 `print(...)` 那行缩得比
  上一行深，python 收到的 `-c` 脚本因此有两行、第二行带缩进。本机拿同一个提交
  （`96d5eff`）原样构建镜像、原样跑同一条单行命令，全部通过 —— 复现不出来的原因正是
  "本地手敲的是单行"。修法：命令收成一行，并在步骤注释里写明这条 YAML 语义，
  防止日后被"排版"回去（ci.yml 里另两处 `run: >` 的续行是同缩进的，折叠正常，不动）。

## [4.1.0] - 2026-10-24

### 新增（Web 控制台接上「人工提交」—— v3.3 遗留的待办收口）

- v3.3 的已知限制里写得清楚：`--manual-submit` **只到 CLI**，而它"是待办，不是取舍"。
  当时不做的理由（桌面宿主 `gui/app.py` 只有 25% 离线防线、不碰）随 v4.0 删掉桌面宿主
  一起消失，而同样的止损逻辑在现在的"看着窗口跑"入口 —— Web 控制台上原样成立：
  半份问卷一旦交出去就是平台上一条**收不回来**的真实回收记录。后端整条链一直在
  （`pipeline_stages/manual_submit.py` + `run_batch(manual_submit=)`），缺的就是那段接线。
- 接线走的是现成的表单机制，没有新接口：`POST /api/field` 的白名单加
  `manual_submit` 一项 → `RunState` 快照一个字段 → `_run_loop` 传给
  `run_batch(manual_submit=)`。页面上是「✋ 人工提交」开关（默认关，与 CLI 同一默认），
  开跑横幅会多说一句"每一份都停在提交按钮前"。Web 宿主没有无头形态，CLI 那条
  与 `--headless` 的互斥在这里结构性成立，不需要判断。
- 测试：service 两条（开关 → 引擎参数全链、默认值与布尔收窄）、host contract 的
  引擎关键字集合断言更新（少一个参数就是少一条契约，那条测试就是这么设计的）、
  api 一条（字段进快照）、浏览器 E2E 一条（勾上之后要等快照弹回来再看 ——
  后端没接住时 `fillForm` 会把它勾掉，只断言"点完是勾上的"测不出接线断了）。

### 新增（真卷 Q14 的多空填空接通，平台 `type=9`）

- 这道题此前顶着量表分支先抢的 `scale` 判定被按量表作答 —— 答错地方，而 [完整度]
  不拦（探测到了，只是判错型）、[对拍] 只说一次。修法按 `未来优化方向.md` 里量清的
  DOM 事实落地：**不新增题型**（官方对照表里填空早就声称覆盖「多项填空」，
  码表 9 的 accepted 本来就是 `{"text"}`，对拍因此天然闭合），在填空这一类里加
  逐框一态。
- **探测**（`detection.py` 新增 5d 分支）：同题 ≥2 个可见、可写、id/name 形如
  `qN_M` 的 textarea 才认领，只从量表/填空手里抢 —— 矩阵量表的提交槽
  （`input#qN_M`）不是 textarea 不会误伤，"其他____"的选项框（`qN_M_text`）被
  `$` 锚定与选项容器判定挡掉，只剩一框的维持原填空路径。每格的字段类型按
  **verify → 行标签 → 题干**三段分开猜 —— 行标签混进题干一起 match，"姓名"行
  会吃到同一题另一格"手机号"的关键词（猜的顺序里姓名在前）。这段判定抽成
  `verifyFieldOf` / `guessTextFieldFromText` 两个共享函数，与单框填空同源。
- **作答**（`answering_v2` + `interactions.text.js_fill_multi_text`）：逐框生成
  逐框写。有字段类型的格从画像取（同一道题的"姓名"与"手机号"同源一个人），
  认不出的格从短句池**不放回**地取 —— 同题两格一字不差是异常特征；配置给了
  显式候选池（`options`）时每格独立随机。**全部写上才返回 True**：平台对多空
  必答逐格校验，漏一格整题被弹回来。落库仍是 `text` 题型、各格以 ` ┋ ` 摊平
  成一列（`--no-record-text` 的既有口径跟着覆盖），结构签名带上格数
  （`text:2blanks`），单框保持裸 `text`、老锚点不受影响。
- **续填扫描**（`detect_answered_questions`）：多空题按"全部非空才算整题已答"
  整题判定（与矩阵同口径）—— 此前 `/q(\d+)/` 宽松匹配会把"第 0 格有字"当成
  整题已答，半填的题去提交换回来的是平台一句"第 N 题未答"。
- 测试：离线 9 项（分发不许走单框路径、漏一格整题计失败、逐格字段派生同源、
  显式池逐格生效、格数进签名、JS 转义/maxlength/空载荷不谎报）+ 浏览器 E2E 2 项
  （`mock_wjx_real_widgets.html` 新增 Q4，照真卷 Q14 形态：外层 matrix-rating 表、
  两个可见 textarea、行标签姓名/手机号；断言探测抢回、逐框写入、续填整题判定、
  对拍静默）。

### 修复（CODE_REVIEW_v4.0 复审「中期」项与剩余 P2）

**提交成功判定（P2，submit / manual_submit）**

- 提交后 URL 变化不再**无条件**判成功 —— 跳到人机验证页/错误页同样是跳转，
  此前会被记成成功份数。现按负向信号否决：URL 带验证词根，或跳转页上探测到
  验证组件/错误文案（`submit_redirect_veto_script`）→ 继续观察到超时按 unknown；
  干净跳转仍立即判成功（问卷星支持提交后跳自定义网址，强求成功文案会把真成功
  判成 unknown → 下一轮重复提交，那个代价更大）。人工提交同判据，但否决后
  **继续等**而不是收 unknown —— 人在场可能正在完成验证。
- 多页问卷"下一页按钮认不出"与"已在最后一页"区分（`page_nav` 探测带上
  "最后一个分页容器是否可见"）：中段按钮没认出来时判 failed 绝不提交，
  此前两种形状混同，只答了前几页的问卷会被照常交上去。

**身份证整条链接通（P1→P2，detection / answering_v2 / persona）**

- `detection` 填空字段分类补 `idcard`（verify 属性与题干两条路）—— 此前含
  "身份证"的填空题被填入随机中文短句，数据必废；
- `answering_v2` 接线 `field == "idcard" → p.id_card` —— persona 精心生成的
  ISO 7064 真校验位证件号当了三版死字段；
- `persona` 新增 `birth_date` 字段：身份证出生段与 `birth_date_text()` 同源，
  同卷的"身份证"与"出生日期"两题月日不再互相矛盾；出生日按真实月历抽
  （此前恒 ≤28 号，29/30/31 从不出现）；
- `_REGIONS` 名录直存 GB/T 2260 **真实 4 位市码** —— 此前 6 位区划 =
  省码 + 截断名录下标+1，山东临沂曾拿到日照的 3711 段，批量数据可被区划码
  反查识破。

**浏览器层（P2，driver_factory / stealth）**

- `WJX_BROWSER_BINARY` 等环境变量在 UC 分支同样生效（此前只由 Edge 与原生
  Chrome 应用，容器里 use_uc=True 时静默失效）；
- `--inprivate`/`--incognito` 只在**没给** `--profile-dir` 时启用 —— 隐私会话
  不加载既有 profile 的登录态，两个一起给等于"跨批次复用登录态"永远失效；
- `Sec-Fetch-*` 四件套移出全局追加头 —— setExtraHTTPHeaders 作用于每个请求，
  真实浏览器对 XHR 发 empty/cors，全 document 头本身就是可检特征；
- stealth 删除 contentWindow 全量劫持 —— 同源 iframe 的 self/parent/top 全错、
  `contentWindow === window` 这个过强不变量本身就是检测点。

**其余 P2/P3**

- `plan._weights_for` 改走锚定查表（带锚条目按题干认领、认不到绝不退回答题号），
  并拒负权重（此前负权重能让 `_quotas` 产出负配额）；计划 notes 增加取数口径声明。
- `config_io.validate_weight_config` 新增锚点互撞检测（两条锚点认领同一道题时
  配置期报出，此前运行期按文件序静默首中）；`scale_min` 非整数返回错误列表
  而不是自己抛（公开契约修复）；`save_weight_config` 改为临时文件 + `os.replace`
  原子写（此前"另存预设"中途被杀会毁掉用户已有配置）；`apply_weight_config(replace=True)`
  组装后一次性 update（消除热更新 clear→refill 的中间态窗口）。
- `reliability`：`implicit_dimension` 显式传扫描上限（此前静默吃 5000 行默认截断）；
  反向题按**该题自身**观测值域翻转（此前用维度合并值域，混刻度时会越界）。
- `reverse_fill.preflight` 增加 `with_columns` 开关：`begin_replay` 在探测发生前
  不再输出列计划假警（此前每道题列都吃一条 blocked，训练用户忽略告警）。
- `webui`：`get_db` 懒构造加初始化锁（此前并发首调会各建一个连接）；`get_log`
  锁内取快照（此前直接迭代 deque，并发 append 会 RuntimeError → 500）；
  `history_answers`/导出显式放大 `query_answers` limit（默认 5000 静默截断，
  大批次明细缺行）；`_TYPE_LABELS` 补 `matrix_scale`。
- `cli`：`-n` 改哨兵默认值（显式传恰好等于默认的份数不再被当成没传）；批次内
  Ctrl+C 标记 interrupted 后**继续上抛**，main 以非零码退出（与预约等待期口径
  一致，别让 cron 以为跑成了）。
- `answering_v2`：`scale_max < scale_min` 时返回 `scale_min` 而不是
  `random.choice([])` 崩溃；age 字段的 min/max 非数字回退默认档。
- 工程面：`scripts/` 纳入 pyright 门禁（三个门禁脚本此前只有行为测试没有类型
  检查，暴露的 4 条已修）；`webui/api.py` ROUTES 表缩进修正；ci.yml 注释的
  "webui 那 8 项"更正为 10 项；tests/conftest.py 文档里"e2e job 现在是
  continue-on-error"的过期表述更正。

### 修复（CODE_REVIEW_v4.0 全量复审的落地）

**P0 两条：信度计划与投递纠正接不到主流量**

- single/multi（问卷上最常见两类题）的生成从 v1 `answering.build_answer_strategy`
  切到 `answering_v2.generate_answer`（`question_stage._v2_selected`）。此前
  `plan.forced_choice` 与 `distribution.adjust` 全仓库只接在 v2 上 ——
  `--alpha-target` 为 single 精确建了配额、打印"计划已建"，配额却永不兑现；
  `--drift-correct` 收了 single/multi 的统计却从不施加纠正。v1 模块与
  `tests/test_answering.py` 随之退役，"两代生成器并存"这一结构性根因移除。
- distribution 反馈环键域错位修复（`question_stage._distribution_picks`）：此前把
  1-based 的选项 value / 量表分值直接喂给 `buffer_answer`，而 `adjust` 按 0-based
  权重下标取数 —— 0 号选项恒被判"欠投"顶满 factor 上限、其余修正整体错一位、
  末位份额永远丢弃。现统一换算（single/multi/dropdown 按 `choices.index`、量表按
  `val - scale_min`）；矩阵与排序**不入账**（统计单位不同，宁可少纠正不可对错账）。

**P1：续传链路（CLI 与 WebUI 同根的三个洞）**

- 历史库新增 `submissions` 逐份成败表（`record_submission_result`），每份出结果
  即写，不再依赖"批次收尾才落库"的 `runs.success_count` —— 此前进程硬崩后该列
  停在 0，`--resume` 守卫恒假，结局是"按全新批次开始"把已提交的份数原样重交。
  续传起点收敛为 `history.resume_progress()` 单一真相，老批次无逐份行时自动
  退回收尾计数。
- WebUI 续传口径补上 CLI 已修过的同款 bug（`service._apply_resumable_run`）：
  `attempts_cap` 少减 fail（恢复后多跑 fail 份）、起点不跳失败轮（新份
  `submission_index` 撞号，`INSERT OR REPLACE` 覆盖旧明细）、`fail_count` 不恢复
  （收尾把上批失败数清零）。CLI 侧 `resume_start_idx` 同样补上 `+ fail`。
- WebUI 起点横幅与确认框文案改为"第 N 次尝试"口径，不再与"第 N 份"混称。

**P1：其它**

- `webui/server.py`：`/api/events` SSE 分支此前在 `Api.handle` 的 Host/Origin
  校验**之前**直接返回，是同源防线的唯一旁路 —— DNS rebinding 后攻击者页面可
  持续读会话快照与日志流。现补齐同样的两道检查。
- `cli.py` 多问卷队列退出码改用累计值 `total_fail`（此前用循环残留变量 `fail`，
  前几批失败、最后一批全成时退 0）。
- `verification.py`：关键词"请点击"移出 body 全文匹配 —— 题面含这条普通指令时
  每 2 题一次的探测立即误判"有验证"，整批每份空等 120s 判失败；非 Windows 降级桩
  从不可达的 `except ImportError` 改为 `sys.platform` 判定。
- `detection.py` 已答扫描的填空分支补上与 `detect_questions` 相同的
  `offsetParent === null` 守卫 —— 缺它时，真卷上装着量表标注文字的隐藏 textarea
  会把未答量表题报成已答、被续填整题跳过。
- `interactions/_scripts.py`：`fill_text_script` 补 maxlength 截断（超长文本此前
  会被平台校验整格清掉、只能判 unknown）；`fill_sort_script` 删掉架空"认不出的项"
  守卫的补齐循环 —— 此前 order 引用不存在的选项时静默错序并记成功。
- `utils.weights_are_usable` 补负权重判定（混合正负此前穿透运行时防线：numpy
  路径除零或抛 ValueError，random.choices 路径静默偏置）；`weight_text` 未知题型
  兜底（matrix_scale 的主路径）补 `_bad_number` 检查。
- `driver_factory.py`：`user-agent=` 启动参数补 `--` 前缀 —— Chromium 只把
  `-`/`/` 开头的 token 当 switch，此前 UA 参数被当位置参数丢弃，UA 伪装实际全靠
  CDP override 兜底且失败处无留痕。

**低成本 P2/P3**

- `webui/service.get_db` 懒构造加初始化锁（此前两个请求线程并发首调会各建一个
  连接，一个被覆盖后无人 close，还绕过库内单连接锁）；`webui/api.get_log` 改为
  锁内取快照（此前直接迭代 deque，并发 append 会 RuntimeError → 500）。
- `.dockerignore` 新增：此前 `COPY . ./` 会把 `data/history.db`（含填空题原文
  PII）、虚拟环境与 coverage 产物整棵打进镜像，而 docker-smoke 在干净 checkout
  上构建结构性发现不了。
- `ci.yml` 钉住 pyright 版本 1.1.414（pytest/ruff 都钉了，唯独这一步拉最新版，
  一次上游发版就能让 0-error 门禁无因变红）。
- 文档口径：`docs/cli.md` 导出文件名改为实际的 `history_answers.csv`；
  `docs/config.md` 与 `examples/` 的 schema_version 示例升到 3.0；
  `.gitignore` 补 `.qoder/`、去掉重复的 `.env`；删除 v4.0 遗留的 `gui/` 编译缓存。

### 门面口径

- 四份门面文件（`CONTRIBUTING.md`、`SECURITY.md`、`.github/PULL_REQUEST_TEMPLATE.md`、
  `.github/ISSUE_TEMPLATE/*`）写在 v3.3 的现实里，v4.0.0 把桌面宿主整棵树删了之后没人回头看：
  PR 模板的覆盖率命令还写 `--cov=src --cov=gui`（`gui/` 已不存在，且它教人绕过
  `readme_coverage.PACKAGES` 那个权威名单）；E2E 那条少了两个 `--require-file`，照它抄会连
  "新宿主整片被吞成 skip"都测不出来；"人工介入走系统弹窗"那句连同 `messagebox` 一起退役了，
  现在 Web 侧的确认是一条 SSE 反向通道（`webui/confirm.py`）。
- `SECURITY.md` 补「本地控制面」一节，四条都按代码读出来写：绑定没有 `--host` 开关、
  浏览器来的请求过 `Host` 回环 + `Origin` 同源两道、**`Origin` 缺席即放行所以本机任意进程
  可驱动**、清空历史要 `purge_preview` 认范围再带一次性凭据 `purge_confirm`。
  据此把"端口挪出回环"定性为配置风险而不是实现漏洞。

### 修复（Web 控制台里根本没有「扫码」这个入口）

- 用户看着界面问出来的：「为什么没有扫码的选项」。查下来后端整条链都在 ——
  ``POST /api/qr``（base64 收图、写进自己建的临时目录、用完删）、
  ``WebService.import_qr``（缺 opencv 给"二维码模块未加载"、解不出来不动你已填的 URL）、
  ``src/qr_utils.py`` —— 唯独 ``webui/static/`` 里连 ``qr`` 这个词都没出现过，
  页面上只有一个 ``accept=".json"`` 的导入配置输入框。
- 为什么一层门禁都没拦住：§4 第 3 行那条对拍打到的是 service 与 HTTP 两层，
  而浏览器用例只会点页面上**存在**的按钮。"控件缺失"这个形状对
  1454 项离线用例和 34 项浏览器用例都是隐形的 —— 与"文案指向已删除的宿主"同一类，
  只能靠真的看一眼界面。
- 补的是那一段：``index.html`` 加 **📷 二维码导入** 与一个 ``accept="image/*"``
  的隐藏 input（与「📂 导入配置」同一个形状），``app.js`` 里 ``FileReader`` 读成
  dataURL、**剥掉 ``data:image/png;base64,`` 前缀**再 POST（8MB 的整条请求体上限
  是按请求算的，手机拍的图本来就不小）。
  **刻意不按 ``availability.qr`` 置灰**：§4 钉过的降级顺序是"缺 opencv 也让你选，
  选完才说缺什么"，置灰等于把这条改回去。
- 位置放在 **问卷 URL 那一行的右边**，不在下面那排动作按钮里 —— 扫码就是"填地址"的
  另一种输入法，跟「探测 / 导出 / 另存 / 导入配置」并列会让人以为它是批次的一步。
- 新增浏览器用例 ``test_a_qr_image_picked_in_the_page_fills_the_url_field``：真选一张
  **能解出目标链接**的二维码图（``tests/fixtures/qr_sample.png``，OpenCV 的
  ``QRCodeEncoder`` 生成并回读验证过），断言控件在、到的字节仍是 PNG 头且长度一致、
  URL 落进输入框、``busy`` 收回去。解码器在本文件里是替身（CI 那条 leg 不装 opencv），
  所以"用替身的地方"从三处改成四处，真解码仍由 ``tests/test_qr_utils.py`` 那两条负责。
- 两条反向验证：删掉 ``app.js`` 里那个 change 监听 → 用例红；从 ``index.html`` 删掉按钮
  → 用例报错。本文件模块文档里"只有三处替身"那句同步改掉。

### 文档（README 瘦回标准仓库的形状，细节搬到 `docs/`）

- README 长到 663 行还在涨：参数一览表、权重 schema、工作原理全链路、术语表、落库结构、
  覆盖率缺口表全堆在首页，而这些是"查"的东西不是"读"的东西。现在首页只回答
  「这是什么 → 怎么跑起来 → 边界在哪 → 文档在哪」，其余搬到
  ``docs/cli.md``（CLI 全量：示例、参数、三态、断点续传、统计类开关、隐私）、
  ``docs/config.md``（权重配置与那条量表式矩阵的边界）、``docs/architecture.md``
  （工作原理 / 分层 / 题型边界 / 术语 / 落库）、``docs/coverage.md``（覆盖率口径与已知缺口）。
- 生成块跟着搬家：``scripts/readme_coverage.py`` → ``scripts/coverage_doc.py``，落点从
  ``README.md`` 改成 ``docs/coverage.md``。搬走块**不等于**放开首页手写数字的口子 ——
  "一位小数的百分比只许出现在生成块里"那条判据现在同时扫 README 与口径文档
  （``tests/test_doc_consistency.py``），并新增一条：README 里不许留哨兵。
- 首页不再手写测试条数（此前的"离线 1454 + 浏览器 35 = 1489"那组）。它们和覆盖率
  数字一样会腐烂，而唯一不会腐烂的说法是"跑一下看输出"；``docs/coverage.md`` 只保留
  与 skip 口径有关的那部分叙述，条数交回给运行结果。
- 题型数量的对拍从"只扫 README"扩到 ``docs/*.md``（``docs/design`` 与 ``docs/reviews``
  是当时的记录，冻结不扫）。顺手修了一个假阳性：``哪一类题型`` 里的"一"不是数量断言。
- 代码里指向已搬走章节的注释跟着改口（``src/config.py`` 的「方式一」、
  ``src/dialogs.py`` 的「仍然没有防线的地方」、测试里几处"README 缺口表"），
  历史叙事那类（"当年 README 写着 25% / 13%"）保留原话，只把时态钉死。
- 新增 ``tests/test_doc_links.py``：对用户讲话的那几页（README / CONTRIBUTING / SECURITY
  与 ``docs/`` 根下）里每个本地链接查三件事 —— 文件在磁盘上、锚点按 GitHub 的 slug 规则
  真存在、目标文件在版本库里。三条都是这次搬家自己踩到的：``docs/config.md`` 那个带
  ``matrix_scale`` 的标题算不出锚点；``.gitignore`` 的 ``docs/*`` 让新文档进了磁盘却没进
  仓库。三条各做过反向验证（改掉标题 / 链一个不存在的文件 / 链一个被忽略的草稿），
  分别让相应用例变红。

## [4.0.0] - 2026-09-26

### 删除（桌面版 Tkinter 宿主退役 —— 入口从三个变成两个）

- 删掉的：``gui/``（10 个文件 4631 行）、``tests/test_gui_*.py``（7 个文件 3241 行 / 190 项）、
  ``run_gui.py``、控制台脚本 ``wjx-gui``、``conftest.py`` 的会话级 ``tk_root`` 基座。
- 同批删掉的是**跨宿主对拍本身**：``tests/test_host_parity.py``（23 个函数 / 30 个用例）与
  ``tests/test_weight_parser_parity.py``。它们的期望值在上一节（D-1）已经降级成 webui 单侧
  字面量 —— 先转换再落刀，就是为了这一刀下去"这些数该是多少"仍然有人钉。
- 跟着搬家的判据：续传确认框那 11 条（原 ``tests/test_dialogs.py`` 第 2 节，靠未绑定方法
  调 ``SurveyGUI._apply_resumable_run``）改写成 webui 侧的 5 条（含五个字段之间的**等式**、
  确认文案里的 Run 号与份数、续传查询按 500 字符截断键、恢复权重用整体替换）；
  整卷 13 题的解析接线改成一条字面量用例；数据根与三条路径从"和桌面版逐条比对"
  改成写死路径。入口 ``tests/test_webui_entry.py`` 15 → 16 项。
- 保留的：``src/`` 全套引擎与 ``src/weight_text.py``、``src/qr_utils.py``（这两块当年就是为了
  给两个宿主共用才从 ``gui/`` 里抽出来的）、``docs/design/DESIGN_webui.md``、以及
  ``tests/test_history_schema_contract.py``（原 ``test_history_gui_contract.py``，改名是因为
  它钉的是 schema 列名，与哪个宿主在消费无关）。

### 迁移（从 3.x 升上来要动的三处）

1. ``wjx-gui`` 与 ``python run_gui.py`` 都没了：要么 ``wjx-web`` / ``python run_web.py``
   （浏览器里的控制台，操作一项不少），要么 CLI。数据树、``configs/`` 与 ``data/history.db``
   的**位置与格式都没变**，老库直接接着用。
2. ``WJX_MOTION=0`` 这个开关随桌面版一起走了 —— Web 控制台的动效由 CSS
   ``prefers-reduced-motion`` 统一决定（系统级开关，页面兜底样式里也有一份）。
3. 装过旧版本的话，``pip install -e .`` 重装一次才会把 ``wjx-gui`` 这个入口从脚本目录里摘掉。

### 门禁与口径

- 覆盖率范围从 ``--cov=src --cov=gui --cov=webui`` 收成两包；``scripts/readme_coverage.py`` 的
  ``PACKAGES`` 是权威名单，``ci.yml`` 与它不一致会红。
- **缺口清单不再允许"整组豁免"**：``coverage_gaps.json`` 里那条 ``group_exempt_prefix: "gui/"``
  删掉了，于是"某个包整体低于门槛却一条理由都没登记"这种形状从此无处藏 —— 原先它
  恰好被 gui/ 用着，那 2222 条语句的 89.5% 是靠豁免而不是靠理由过关的。
- 测试数：离线 1735 → **1454 项**（CI 干净口径 1450 passed + 4 skipped）、浏览器 **34 项**、
  合计 **1488 项**。删掉的大头是 190 项 GUI 用例、30 项跨宿主对拍、49 项解析器对拍
  （其值已在别处）、13 项桌面版续传用例；这一轮补回的是 6 项 webui 侧字面量用例
  （续传 4 + 整卷接线 1 + 入口路径 1）。
- 覆盖率：TOTAL **93.2%**（CI 口径，两包），``src/`` 91.7%、``webui/`` 99.1%。
  删掉低覆盖的那一整块之后总口径涨了 0.8pp —— 这不是"质量变好"，只是**分母换了**，
  所以两口径的差（开发机比 CI 高约 0.2pp：``src/`` +0.3pp、``webui/`` 不变）与缺口清单
  才是该盯的东西。

### 门禁（CI 红了而本地按 CI 口径全绿 —— 给这种情况装一个能读的出口）

- 起因是**一条还没查明的红**：`tests/test_webui_e2e.py` 推上去之后 `e2e` job 开始红
  （`fdb4487` 及以前是绿的，两条离线 leg 始终绿）。本地按 CI 口径复现 —— HEAD 用
  `git archive` 导成干净检出（没有 `configs/`、`data/`、`.pytest_cache`）、
  `.venv-ci313` 只装 `requirements*`、`PYTHONIOENCODING=cp437`、CI 原样命令
  `pytest tests/ -m integration -v` —— **33/33 全绿**。分歧卡在一个机制上：
  Actions 的**日志**匿名 API 是 403（要登录），只有 check-run 的**注解**能匿名读，
  而 pytest 从来不写注解。于是"红在 runner、本地查不到"这种局面无解，除非有人搬日志。
- 新增 `scripts/ci_annotate_e2e.py` 与 e2e job 里一步 `if: failure()`：把
  `e2e-junit.xml` 的失败搬成注解，并且**按 junit 的标签把两种红分开** ——
  `<failure>` 是用例自己断言失败（界面、时序、代码回归），`<error>` 是 fixture 在
  setup/teardown 炸的（driver 起不来、端口 bind 不上）。这两种红的查法完全不同，
  而以前要从日志里人工翻几十行才知道是哪种。标题里带上转义后的用例名，正文带异常原文
  和正文里那几条 `E ` 行。
- 顺带把 `ran` / `skipped` 计数也写进注解：`tests/conftest.py` 会把"浏览器/驱动自身
  故障"降级成 skip，那种降级只出现在日志里，匿名侧同样看不见 —— 这正是
  `scripts/e2e_gate.py` 数 junit 的同一个理由。
- 两条实测细节：脚本**永远退 0**（事后取证不该把 job 变得更红）；第一版在 cp437 控制台
  上直接 `UnicodeEncodeError` 死了 —— 注解正文里必然有中文，而本机 cp936 测不出来，
  现在开头就把输出流 `reconfigure` 成 UTF-8。
- 契约测试 `tests/test_ci_annotate_e2e_script.py` 7 项：两种红分得开、命令语法不被
  用例名里的 `::` 腰斩、真换行与 `#` 走 `%0A` / `%23`、skip 计数在、缺文件与坏 XML
  各自报错但仍退 0、超配额截断要明说截了几条。
- **这条注解当天就把红抓到了**：推上去的下一个 run 里 `failure=1`，名字与断言原文
  直接可读 —— `tests/test_webui_e2e.py::test_pressing_stop_brakes_the_batch_at_a_round_boundary`
  的 `assert page.find_element(By.ID, "btn-run").is_enabled() is True` 拿到 `False`，
  其余 32 项全过、`skipped=0`。省掉的是"再来一轮 + 等人搬日志"。

### 修复（那条红的真身：`running` 变回 false 没有推送通道）

- 真缺陷，与前两条同族（长跑期间状态条写"就绪"、历史栏批次结束后不作废）：
  `RunSession.finish_run()` 把 `running` 置回 `False` 之后只走 `set_status` →
  发的是 `status` 事件，而按钮禁用态由 `state.running` 驱动 —— **`status` 事件不带
  `state` 载荷**。于是"跑完了"这件事只能靠下一次 HTTP 往返、SSE 重连的 `hello`，
  或队列溢出触发的 `gap` 才落到界面上。
- 为什么只有 runner 上红：批次收尾时那条在途的 `POST /api/stop` 响应带着
  `running=true`，本机快，它在收尾之前就送到了；runner 慢一点，它就正好盖在收尾之后。
  这不是 flake，是**一个必然发生、只是被速度遮住的竞态**。
- 修在 `webui/session.py`：`start_run` / `request_stop` / `finish_run` 三处在
  `set_status` 之后各补一次 `emit_state()` —— 运行态的每一次变化都该有推送通道，
  不该只由点击它的那个浏览器自己的响应告知（第二个标签页永远收不到）。
- **本地按 CI 口径复现了这条红**：给 `post_stop` 的响应人为加 2 秒延迟 → 修之前
  `assert False is True`（与注解里那条一字不差），修之后同延迟下全绿。
  反向也验：只摘掉 `finish_run` 的广播、保留延迟，立刻红回来。
- **顺带修掉本次取证暴露的另一条自身缺陷**：那条用例末尾写的是"历史栏至少 3 批"，
  等于依赖同模块前面几个用例攒下的批次 —— 单独跑就红，而本文件开头明明写着
  "用例之间不许有先后依赖"。改成只查这一批的特征（`interrupted` 全模块只有它造得出）。
- 回归测试 2 项（`tests/test_webui_service.py`）：三处生命周期必须广播 `running`
  且广播出去的 `rev` 等于当前值；空跑时按停止不许白推一次。
- 数字：离线 1660 → **1662 项**（CI 干净口径 1658 passed + 4 skipped）、integration
  仍 **33 项**；TOTAL 91.1% 未动，`--check` 绿；ruff / pyright 全 0。
  **runner 已实测转绿**（run 33：`test (3.13)` / `test (3.10)` / `e2e` 三条 leg 全 success，
  step 6 取证正确地 skip、step 7 gate 通过）—— 这是三次推送以来第一次。

### 门禁（skip 会骗过全局计数 —— 给浏览器 leg 的两个文件分别点名）

- 上面那条红能看见，是因为它**没被降级**（`call` 阶段断言失败）。反过来如果它当初表现为
  "驱动起不来 → `tests/conftest.py` 吞成 skip"，那条 leg 依然全绿：`e2e_gate.py` 此前只有
  一个全局 `--min-run`（默认 1），而"作答那 25 项"照样跑，`ran=25 >= 1` → 过。
  **新宿主唯一的真浏览器防线可以整片消失而没人知道。**
- 补 `--require-file`（可重复）：点名的那个文件必须**至少一条真跑过、且不许整片 skip**。
  CI 里两份都点名：`tests/test_e2e_integration.py`（25 项）与 `tests/test_webui_e2e.py`（8 项）。
  路径与点号模块名两种写法都认（`tests/test_x.py` / `tests.test_x`），且按 `.` 边界匹配 ——
  `tests/test_webui_e2e_extra.py` 不算 `tests/test_webui_e2e.py` 跑过。
- 退出码语义没动（0 过 / 1 没真跑 / 2 报告读不了），"点名的文件整片 skip"归 1：
  它是"这条 leg 什么都没证明"，不是"配置写错了读不动"。输出照旧全 ASCII（runner 控制台编码不固定）。
- 两次实测都在真报告上做，不用合成 XML 自证：一份 33 项的真实 junit 下 `25/25` 与 `8/8`
  各自点名通过；把那 8 条改写成 `skipped` 之后 `ran=25`（旧口径会绿）而新口径退 1 并指名文件。
- 契约测试 `tests/test_e2e_gate_script.py` 16 项（这个脚本此前一项测试都没有）：
  全 skip / 空报告 / 缺文件 / 半截 XML / 无 `<testsuite>` / 部分 skip 仍算过 /
  同名前缀不算数 / 两种路径写法 / 多个点名里任一条不合格即红。
- 数字：离线 1662 → **1678 项**（CI 干净口径 1674 passed + 4 skipped）、integration 仍 33 项、
  TOTAL 91.1% 未动；ruff / pyright 全 0。

### 变更（退役 Tk 的第一件不是删，是拆耦合：`qr_utils` 从 `gui/` 移进 `src/`）

- §10 第 7 步开工。第一处硬耦合在 `webui` 自己身上：`session.py` 与 `service.py` 都
  `from gui.qr_utils import decode_qr_from_image` —— 一个**宿主无关**的模块（零 tkinter，
  提示全走 `src.dialogs` 间接层）住在准备退役的包里，真删 Tk 会把它一起带走。
  移到 `src/qr_utils.py`，四处 import 改指（`gui/controller.py` 两处、webui 两处）。
- 它的失败路径契约此前埋在 `tests/test_gui_panels.py` 第 12 节，跟着整文件的
  `importorskip("tkinter")` 门槛一起被罩着 —— 拆成独立的 `tests/test_qr_utils.py`。
  不拆的话，"删掉 GUI 测试"会顺手删掉一条与 GUI 无关的防线，而这是这条线唯一
  钉住"解不出必给 None、失败只提示一次、是哪一类"的地方。
- **代价立刻显形**：`gui/` 是覆盖率口径里的组豁免（`group_exempt_prefix`），`src/` 不是。
  模块一搬过去 `--write` 就当众红 —— `src/qr_utils.py` 只有 52%，缺口全在"真的解一张图"
  那 16 行（要 OpenCV，CI 口径不装可选依赖，两条真读图用例 skip）。按本仓库的规矩
  写进 `coverage_gaps.json` 登记理由，不为了绿而扩豁免。
- 口径：`src/` 92.3% → **92.0%**、`gui/` 84.1% → **84.6%**（11 个文件 → 10 个），
  TOTAL **91.1%** 不动。
- 数字：离线 1678 → **1679 项**（缺口清单多一行，参数化用例 +1；CI 干净口径 1675 passed +
  4 skipped）、integration 仍 **33 项**全绿；ruff / pyright 全 0。
- 第 7 步剩下的两块（§11 的条件）：**① parity 清单 16 行只有 3 行有跨宿主对拍**、
  **③ README/CHANGELOG 仍以桌面版为主**。这两块不补齐就删，等于把 13 行用户表面
  从"两个宿主可比"降级成"只有 webui 自己说它对"，而且永久不可追回。

### 对拍与修复（第 7 步补的第一行：续传之后表格要真的长出行）

- 清点 §4 那 16 行时抓到一处**真差距**，不是缺测试：断点续传恢复上次权重时，桌面版调
  `WeightPanel.restore_from_config` 按 cfg 反构出表格行；webui 只写 `session.weight_texts`，
  而表格是按 `session.questions` 渲染的 —— 没探测过那里就是空的。于是确认框那句
  "✅ 上次权重已自动恢复到表格，可在配置区检查 / 修改后再启动"在 webui 里是**一个做不到的
  承诺**：权重本身没错（`weight_config_snapshot` 对，跑批不受影响），但人看不见也改不了。
- 按第 4 步那条纪律办：规则先抽成共用一份 —— `src.weight_text.reconstruct_questions`，
  **逐字照桌面版，连两条已知粗糙一起留着**（未知题型给两个占位选项，因此 `sort` 反构出来
  是"2 选项"、与 weights 的行数不对应）。搬家不改行为，第 7 步才安全；要修就一处修。
  webui 侧新增 `WebService.restore_table_from_config`：没探测过 → 反构行；已探测过 →
  以探测结构为准，只刷表上有的题号（同一条判据，不凭空造孤儿键）。
- 三层测试各归其位：对拍 1 项进 `tests/test_host_parity.py`，比两个宿主恢复出来的行结构与
  第 4 列文本 —— 那两列文本是**两条不同的代码**算出来的（桌面版 `populate` 从全局
  `WEIGHT_CONFIG` 取默认，webui 逐行走 `format_weights_for_entry`）；规则本身 8 项拆成
  `tests/test_weight_reconstruct.py`（纯数据、不碰 tkinter，删掉 Tk 之后还要留下）；
  webui 行为回归 2 项进 `tests/test_webui_service.py`。
- **反向验过**：把 `restore_table_from_config` 退化成修之前的静默写法，那条对拍立刻红
  （webui 0 行 vs 桌面版 4 行）。
- 顺手关掉测试基座的一条漏：`gui_window` 夹具不关构造期"孤儿批次收尾"懒开的那个 SQLite
  连接，进程退出时留一条 `ResourceWarning: unclosed database`。现在夹具收尾时关掉它。
- 数字：离线 1679 → **1690 项**（CI 干净口径 1686 passed + 4 skipped）、integration 仍 33 项；
  TOTAL 91.11% → **91.13%**，生成块已 `--write` 重生成、`--check` 绿；ruff / pyright 全 0。
- §11 条件①的进度：16 行里 **4 行**有跨宿主对拍（原 3 行 + 反向回填）。

### 对拍（§4 第 4、5、11 行：配置工件、开机自动载入、孤儿批次）

- 四条新对拍都长在 `tests/test_host_parity.py`（现在 10 项）：
  - **同一张表按「导出配置」** → 两个宿主落到盘上的 JSON 除宿主标签之外逐键相等
    （`config`、`schema_version`、`meta.name`、`meta.survey_url`、题数；标签
    `GUI 导出` / `Web 界面导出` 明写成唯一允许的例外，与 `error_suffix` 同一手法）。
    导出是用户唯一能带走的工件，这里分叉等于两个界面互毁配置。
  - **交叉导入**：桌面版导出的文件给 webui 读、webui 导出的给桌面版读，
    两边最终的 `WEIGHT_CONFIG` 必须是同一份。
  - **开机静默载入默认配置** —— 没有对话框、没有人点，"打开工具就生效"那条路：
    同一份文件 → 分布相同、表格里的文本相同，而且**两句日志逐字相同**。
  - **孤儿批次收尾**：同一份"90 分钟前的 `running`"喂两个宿主，改判后的 `status` 与那句
    `[历史] 已把 1 个未正常收尾的批次改判为 failed` 都要一致。这条判错方向的代价是对称的：
    不改判 → 下次提示"从早已死掉的批次继续"，续传它可能直接重复提交；改判过头 →
    真该续的那批永远问不出来。
  - 外加一条措辞对拍：缺 `src/config_io` 时三句拒绝的话逐句相同，并且不许多做任何一步。
- 踩到的一处基础设施值得记：`WebService` 的 `save/load/validate_weight_config` 默认是
  `None`，由真入口 `webui/__main__.build_service` 注入。对拍里直接构造 `WebService` 而不注入，
  测到的其实是"缺依赖降级"那条分支 —— 症状是**导出静默不写文件**，红成
  `FileNotFoundError` 而不是红成"两边不一样"。第一版就是这样，加上 `CONFIG_IO` 注入才走到真路径；
  这条写进注释留在测试里。
- 四条都有牙，各改一处生产文案或退化一个方法验过：webui 导出标签改成 `GUI` → 红；
  桌面版缺依赖措辞改一个词 → 红；`auto_load_default_config` 改成立即 `return` → 红；
  `_reap_orphans` 那句"已把"改成"已将" → 红（红的时候两边原文都打出来，不用猜哪句变了）。
- 数字：离线 1690 → **1695 项**（CI 干净口径 1691 passed + 4 skipped）、integration 仍 33 项；
  TOTAL 91.13% → **91.39%**（这几条对拍真的在执行 controller 与 service 的导出/载入路径）；
  ruff / pyright 全 0。
- §11 条件①的进度：16 行里 **7 行**有跨宿主对拍。

### 对拍（§4 第 10 行：续传答"是"与答"否"，两个方向都钉）

- 上一条只钉了"答否"的一半；这次把**两个答案**都放进同一棵种好的历史库里对：
  同一条 `interrupted` 批次（计划 7 份、已成功 3 份、带着上次的权重），分别答"是"与答"否"，
  比两个宿主交给 `run_batch` 的 `resume_start_idx` / `attempts_cap` / `total_target` /
  `success_count` / `run_id` / `weight_config_snapshot` 与恢复出来的表格文本。
- 两个坏法方向相反，所以两个都要钉：把"不续传"写成"什么都不恢复" → 用户的权重像没存过；
  把"续传"写成从第 K 份（而不是 K+1）开始 → 平台上多一条**收不回来**的重复回收记录。
- **不只看"两边相等"**：每条分支各配一条绝对值断言（答"是"必须是 `4 / 4 / run_id == 那条批次`，
  答"否"必须是 `1 / 7 / run_id is None`）—— 只比相等的话，两个宿主一起错照样绿。
  这条纪律是 `Assertion reference frame` 那次教训的延续。
- 有牙，两处退化分别验过：`attempts_cap = planned - done` 改成 `planned` → 答"是"那格红；
  在"已忽略"那句之后加一行 `weight_config_snapshot = None`（"拒绝就全不恢复"那种 tempting
  写法）→ 答"否"那格红。两处都改回并确认工作树干净。
- 数字：离线 1695 → **1697 项**（CI 干净口径 1693 passed + 4 skipped）、integration 仍 33 项、
  合计 **1730**；TOTAL 91.39% → **91.40%**，生成块已 `--write`、`--check` 绿；ruff / pyright 全 0。
- §11 条件①的进度：16 行里 **8 行**有跨宿主对拍。

### 对拍与修复（§4 第 2、3 行：探测回流与扫码 —— 又抓到一条影响提交内容的缺陷）

- 探测对拍的做法是**同一台假 driver 喂两个宿主**（假件的 `counts` 按"主文档、iframe 0、
  iframe 1…"排布），比回流的题目表、第 4 列预填串、"探测完成，共 N 题（…）"那两句总结、
  以及 `driver.quit()` 次数；两种前置各跑一遍：空配置，和**先导入一份配置再探测**。
- 后半截抓到第二条真缺陷，而且影响的不是显示是**提交内容**：
  先导入配置再探测，webui 会**把刚导入的配置静默丢掉**。链路是三环扣一起的 ——
  `import_config` 只把权重写进"表上已有的行"（新会话里表是空的，等于什么都没写）→
  「探测题目」按等权重预填 → 点「开始运行」时把整张表重新解析并 `replace` 全局。
  桌面版不走这条路：它的 `populate` 默认值直接读全局 `WEIGHT_CONFIG`，所以导入的配置
  一直看得见、也留得住。修法是导入时**表上没有的题号也先记下**（表仍按探测结果渲染，
  不多出幽灵行），而那句"同步到表格 N 道"继续只数有行的，与桌面版逐字同口径。
- 有一条既有的单测 `test_import_syncs_only_questions_that_are_on_the_table` 钉的**正是这个
  错行为**（`assert 7 not in weight_texts`）—— 它当时是"照现状写"的，这次按新契约改名重写，
  并补一条"记下 ≠ 凭空多出一行"。**反向验过**：把 `import_config` 改回只写已有行，
  `[先导入再探测]` 那格立刻红、`[空配置]` 那格仍然绿。
- 其余钉住的东西：iframe 兜底比的是**在哪个帧里读的题**（两边都必须是命中的那一帧，
  收尾都切回主文档 —— 读错帧的样子是"探测成功但题是空的"）；找不到题目元素 / 验证超时 /
  driver 根本起不来这三种失败，两边的话术与"不落题、不谎报成功"一致；
  `_QUESTION_COUNT_JS` 与 `_TYPE_LABELS` 是**刻意复制**的两份（`webui/service.py` 顶部写了
  不 import gui 那一份的理由），复制就会漂，所以直接比这两个常量本身。
- 扫码那三格：模块整体没加载 → 两边都在**开选择框之前**就拒绝（桌面版真去开选择框就红）；
  解出 URL → 都写进字段并说同一句成功话；解不出来 → 同一句失败话，且**不许动用户原来的
  URL**。一处刻意不同没被抹平：webui 会把解出的内容过一遍 URL 校验（只放行 `http/https`），
  桌面版是直接 `url_var.set` —— 那属于 §5 的校验类修复，留在 webui 侧更强。
- 数字：离线 1697 → **1707 项**（CI 干净口径 1703 passed + 4 skipped）、合计 **1740 项**、
  integration 仍 33 项；TOTAL 91.40% → **92.47%**（两个宿主的探测主干路径第一次被真正走
  完，涨了 1.07pp）；ruff / pyright 全 0，生成块已 `--write`、`--check` 绿。
- §11 条件①的进度：16 行里 **10 行**有跨宿主对拍。

### 对拍（§4 第 12 行：日志的 tag 表、行号与不认识的 tag）

- 桌面版那张"每轮结果 → 日志级别"原本是 `on_round` 里的一个**内联字面量**，与
  `webui/service.py:_ROUND_LEVELS` 是两份抄本。先把它提出来成 `gui/app.py:_ROUND_LEVELS`
  才能逐键比 —— 不比就是自己等于自己。认不出的结果两边都退回 `INFO`：
  谁都不许把"未知"当成失败（当成失败会让人误停）。
- 同一条消息流喂两个宿主，比的是：行号连续 +1 且右对齐 4 位（桌面版 `f"{n:>4}"`、
  前端 `pad4`）、时间戳形状 `HH:MM:SS`、以及**不认识的 tag 谁都不许丢字** ——
  桌面版退成 INFO，webui 把原样交给 CSS、没有规则就落回默认色。
- 一条诚实记录：**4 位对齐此前没有任何测试钉着**。把 `f"{n:>4}"` 改成 `f"{n}"` 跑全量
  测试照样绿 —— 现在这条对拍是唯一证人。前端那半用浏览器 E2E 钉（`pad4` 改成 3 位
  立刻红），且必须读 `textContent`：Selenium 的 `.text` 会把前导空格缩掉，那时长相是
  "断言写错了"，实际是取错了属性。
- 三处退化分别验过：`_ROUND_LEVELS["unknown"]` 改成 WARN → 红；gutter 去掉 `:>4` → 红；
  `pad4` 改成 3 位 → 那条 E2E 红。
- 数字：离线 1707 → **1709 项**（CI 干净口径 1705 passed + 4 skipped）、合计 **1742 项**、
  integration 仍 33；TOTAL 92.47% 未动；ruff / pyright 全 0。
- §11 条件①的进度：16 行里 **11 行**有跨宿主对拍。

### 对拍（§4 第 9 行：进度条上那几个数的算法 —— B 段收口）

- "还没跑第 1 次就显示起点，否则显示 `resume_start_idx + current_attempt - 1`"这条规则
  在两个宿主里各有一份抄本（桌面版 `_sync_ui_mirrors_from_state`、webui `_sync_progress`）。
  按 6 组参数比镜像后的四个数与标签字符串，含 `total = 0` 不除零、续传还没开跑时要显示
  第 4 份而不是第 3 份。
- 有牙，且**验出"哪组参数才有牙"**：把 webui 的特例去掉，只有 `(resume=4, attempt=0)`
  那组红，`(resume=1, attempt=0)` 仍然绿（两者结果本来就相同）—— 这条规则只在续传时改变
  结果，用例里少了续传那组等于没测。
- §4 末尾新增「这 16 行的处置」清单：**12 行有对拍、1 行已是同一份实现（CSV 导出）、
  3 行刻意不同或纯显示层**（清理两步确认、历史列宽与上限、缺库黄条），每条写明理由。
  §11 的条件①从此可以按条核，不再是一句"逐条有对拍"。
- B 段一共抓到三条真缺陷，都不是"缺测试"而是"两份实现或两条路径真的走岔"：
  反向回填 webui 不建行、导入配置后探测会静默丢掉配置、日志 4 位行号此前没人钉。
- 数字：离线 1709 → **1715 项**（CI 干净口径 1711 passed + 4 skipped）、合计 **1748 项**；
  TOTAL 92.47% 未动；ruff / pyright 全 0。

### 变更（README 以 Web 控制台为主入口 —— §11 的条件③）

- 「界面」两节调换顺序并改衔：`### 界面：Web 控制台（主入口）` 在前，桌面版降为
  `### 界面：桌面版 GUI（参照实现，后续版本移除）`，并写明它退场的条件在设计稿 §11。
  Web 那节原来写的是"上面那七步一模一样"—— 读者得先读桌面版才看得懂主入口；
  现在反过来：Web 一节自己成立，桌面版那七步作为参照放在后面。
- 五处"GUI 独占"的措辞改掉：三入口写进功能特性与 `pyproject` 的 `description`；
  二维码解析注明两个宿主共用 `src/qr_utils.py`；权重表第 4 列编辑格式、历史的三种用法、
  续传确认框都改成按"界面"说（并标出清理在 Web 控制台里是两步确认）。
- **CHANGELOG 的历史条目一条都没重写** —— 那些行记的是当时的事实（"GUI 双入口"在 v3.0
  确实成立）。把旧条目改成"三入口"是伪造历史，要看的证据是这一条新增。
- 设计稿 §11 补上三条前提到 C 段结束时的状态：**① 按条有结论**（12 行对拍 + 4 行写明
  为什么不对拍）、**② 到位**、**③ 已改写**。于是 D 段（删）成为唯一剩下的动作，
  也是这一整程里唯一不可逆的一步。

### 转换（D 段第一步不是删，是把对拍的期望值降级成 webui 单侧契约）

- 为什么排在删前面：`tests/test_host_parity.py` 那 23 个函数的右边全是"另一个宿主给出的
  值"。`git rm gui/` 之后这些断言不会变红 —— 它们会**变成没人管**：期望值本身从没被写下来过，
  它只以"和那边一样"的形式存在。所以先把值就地钉成字面量，再动删。
- 新增 `tests/test_webui_host_contract.py`（20 个用例，断言右边不出现 `gui`）。23 个函数
  逐条查过去向：**14 个**改由这个文件用字面量钉住（表单 → `RunState` 的 8 个字段与交给
  `run_batch` 的 10 个关键字、`error_suffix` 那句宿主标签、权重表 → 快照、进度 6 组数、
  逐轮那一行的 `(✓n ✕m)`、结果级别表、导出文档的形状、导出件能被同一个宿主读回、导入的
  "整体替换而非合并"、开机自动载入、孤儿批次那句改判、扫码的三段与两种降级）；剩下
  **9 个**在 `tests/test_webui_service.py` 里早就是 webui 单侧断言（探测 5 例、续传的三个
  方向、`config_io` 缺席时的拒绝措辞、日志行号），这个文件不重复一遍。
- 两处是顺手补出来的**新契约**，因为量了一下发现删 Tk 会真的留下洞：
  `_QUESTION_COUNT_JS` 原来只和桌面版那份比"一模一样"，而这条判据只存在于对拍文件里 ——
  实测把 `div.question-rating` 或 `div.field div.label` 从 webui 那份里删掉，
  `test_host_parity.py` 红，`test_webui_service.py` 132 项与 E2E 8 项**全绿**
  （离线替身返回的是写死的题数，选择器少了哪家它不知道）。对拍文件一走，这条就没人看了，
  所以现在钉的是覆盖面本身（radio/checkbox/text/textarea/select、量表四写法、
  矩阵与排序共用的 `div.field div.label`）。
  另一处是 `stop_check` 的**内容**：对拍只检查"关键字里有这个名字"，把它换成恒 False 的
  占位符 30 个用例全绿 —— webui 侧另有 2 项和一条 E2E 能抓，所以这不算洞，
  补它是为了"宿主对引擎的全部责任"能在一处一口气读全（那是长跑唯一的刹车踏板）。
- 负向验证：18 处改坏（`aborted` 的级别、进度起点、导入改回合并、自动载入的守卫去掉、
  导出题数写死、题型中文名、宿主标签……），**17 处让这个文件变红**。没变红的只有一处：
  把 `RunState.snapshot_weight_config` 里的 `int(k)` 改成 `k` —— 全局 `WEIGHT_CONFIG` 的键
  在进快照前就已经是 int，那是个**等价变异**，不是洞。中途有三处先活了下来（`stop_check`
  的内容、自动载入那两条、"导入前先塞一份这份文件里没有的旧状态"），补了用例才有牙。
  做这件事的脚本是临时的，跑完即删。
- 顺带修掉一处类型门禁里的真错：`WebService.__init__` 把 `save_weight_config` 声明成
  `Callable[..., None]`，而 `src.config_io.save_weight_config` 返回落盘路径（`str`）。
  契约测试是第一个把**真函数**传进去的测试 —— 以前所有用例都传 lambda，那个签名一直是猜的。
- 数字：离线 1715 → **1735 项**（CI 干净口径 1731 passed + 4 skipped）、合计 **1768 项**；
  覆盖率口径由 `scripts/readme_coverage.py --write/--check` 重跑确认一致（92.5%，抖动内）。

### 修复（同一张权重表被推两遍：焦点掉了、敲到一半的字被换回去、门禁自己在 CI 上闪）

- 收 D-1 的账时顺手撞上的：整条浏览器 leg（`pytest tests/ -m integration`）**改之前五次里
  红两次**，而单独跑 `tests/test_webui_e2e.py` 永远绿。红点固定在探测那条，抛的是
  `StaleElementReferenceException` —— `wait >= 13 行` 是在**第一次**渲染上过的，紧跟着那条
  `state` 快照又把 13 行原样推了一遍，`renderTable` 无条件 `textContent = ""` 重建，
  手里的行就 stale 了。
- 人在界面上看到的不是异常，是同一件事的另一种形态：**探测完想接着改第 1 题的权重，
  点进输入框的那一瞬整张表被换成新节点，焦点掉、敲到一半的字被服务端的旧值盖回去、
  逐行入场动画重播一遍**。这类只有真浏览器 + 真 SSE 才现形，离线 1735 项对它一无所知。
- 改法是把"内容一样"这件事说出来：`renderTable` 先按 `q/type/n/label/text` 拼一个签名，
  与上次渲染相同就直接返回。表真的变了（改过权重、探测到另一套题、导入配置）照旧重建。
- 新增 `test_an_unrelated_state_event_leaves_the_table_alone`：给第 1 题那个 input 挂一个
  `data-marker`，去点一个与表无关的复选框（`no-record-text`，会经服务端推一整份 state），
  再回来读同一个选择器 —— 标记还在才说明节点没被换掉。**反向验过**：把那行守卫删掉，
  这条 5.95 秒就红。修完整条 leg 连跑三遍 34/34 全绿。
- 浏览器 E2E 33 → **34 项**（webui 那 8 条变 9 条），合计 **1769 项**。

## [3.4.0] - 2026-09-25

v3 第三程：**给同一台引擎再添一个宿主，并且先证明它和桌面版给出的是同一份东西**。
三件事合起来才是这一程：`gui/motion.py` + `gui/ticker.py`（Tk 侧的动效层，纯时序原语
+ 可停摆心跳）、`webui/`（stdlib HTTP + SSE 的本地控制台，第三个入口 `wjx-web`）、
以及钉住两者等价的那批测试。**号从"目标 3.3.1"改成 3.4.0**：未发布块里躺着的不是
修补，而是新宿主 + 新入口 + 两个新模块，按项目开头那句"遵循语义化版本"该走次版本
—— 本仓库历史上十二次发版也全是 `x.y.0`，没用过补丁位。

这一程守的仍然是同一句取舍，只是换了对象：上一程管的是"什么时候允许说话"，这一程管的是
**"什么时候允许换实现"**。三条判据各自落成一道闸 —— 换宿主前必须先跑通一次真实长跑
（设计稿 §10 的止损点）、合函数前必须先逐题型对拍（抓到三条才合并）、并进套件前必须先
在真浏览器里红过一次（这一轮抓到的四条全是"语法合法、Python 全绿、而界面上不成立"）。
反过来，明确不做的也写在纸上：不借 react-bits 的 WebGL 背景与光标物理、不做远程访问、
不删 `gui/`（推到赛后，且 §11 那三条前提目前只到一小块）。

数字：离线套件 1107 → **1653 项**、浏览器 E2E 25 → **33 项**（合计 1686），
`src/` + `gui/` + `webui/` 的 CI 口径总覆盖率 87.9% → **91.1%**，
ruff / pyright 全 0。

### 测试（关掉 README 缺口表里三行）

- **点击式排序题的离线契约** `tests/test_sort_interaction.py` 23 项：`src/interactions/sort.py`
  22.2% → **100%**。这套状态机此前只有 E2E 走过函数体，而它管的正是真卷上那条"排名只活在
  `li` 顺序里、隐藏域 value 恒为 1,2,3"的形态 —— 替身按真卷三条语义建模（点未勾项追加到队尾、
  点已勾项是**取消**而不是排到第二位、名次要过几次读取才写上），钉住的是：
  **click 模式绝不发逗号串脚本**（发了就是往隐藏域写脏数据）、按 value 而非索引点、
  每项都轮询到名次才点下一项、清残留点不完就整题不交、名次迟迟不写只点第一项就收手、
  容器消失 / 选项不存在 / 平台回 False 一律判失败而不是"看起来答了"。
  `mode` 默认值仍是老形态：探测没给出 `sort_mode` 时不许猜新形态。
- **选项交互三个包装函数的离线契约** `tests/test_choices_interaction.py` 9 项：
  `src/interactions/choices.py` 58.8% → **100%**。此前测到"该调哪个填充器"就停了，
  填充器自己发出去的是哪段 JS、平台回什么才变成 `is_ok` 没测过 —— 而 `question_stage`
  正是拿这个返回值决定"批量点不成要不要退化成逐项点"。顺带钉住单选题退化成**单点**脚本
  （批量脚本会先清空该题选中态，对 radio 是多余的一脚）与多选题**一次注入点完**。
- **浏览器门面与清场的离线契约** `tests/test_browser_facade_offline.py` 13 项：
  `src/browser/__init__.py` 52.2% → **100%**。`driver_factory` v2.6 就有替身契约，它上面
  这层唯一的入口反而没人走过：`user_agent` / `headless` / `user_data_dir`（`--profile-dir`）
  必须原样抵达对应工厂，`use_uc` 不许漏给 Edge 工厂，未知浏览器名要带着允许值大声失败；
  每份答卷之间那次清场则是"瞬态 DOM 失效与清理语句自身失败都吞、Ctrl+C 必须穿过"。
- 缺口表由 `scripts/readme_coverage.py` 重新生成：TOTAL 86.2% → **87.0%**，
  离线套件 1108 → **1153 项**（全新检出口径 1149 通过 + 4 跳过）。三条从"仍然没有防线"整行移入"已补齐"，
  基线一列记下登记时的实测值。

### 测试（第二轮：CLI 收尾路径）

- **`tests/test_cli_exit_and_reports.py` 26 项**：`src/cli.py` 74.3% → **84.6%**。其中
  `--report-alpha` 的整段 α 报告、`--url-file` 队列的六个出口、`--save-config` / `--stats`
  的收尾此前**一行都没执行过**。钉住的是：队列的注释行 / 空行 / BOM / 逐行份数、非法计数
  只跳过那一行并说出来（不毁掉整晚）、读不到文件与全空队列退 2、与 `--resume` 及
  `--replay-file` 互斥退 2、预约等待期间被打断退 1 且一次都不跑、α 兜底分组必须自带
  "不是某个构念的信度"那句、`--stats` 读不动库只降级一行、关库失败不盖掉"本批有失败"。
- 三条**报出来但没动**的（都是"顺手改生产行为"的边界外）：
  1. 多问卷队列的退出码只看最后一份 —— `src/cli.py:1268` 用的是循环变量 `fail` 而不是
     `total_fail`，前面几份全失败、最后一份成功会退 0。已按现状钉住并写明修法（那一处改
     `total_fail == 0`，同时把断言改成 `code == 1`），等定夺。
  2. `create_driver` 不 `strip`（`src/browser/__init__.py:78`）—— 手改的配置里写 `"edge "`
     会 ValueError（大声失败，不算静默出错）。
  3. 收尾那五处 `except Exception: raise_non_recoverable(e)`（`src/cli.py:1230-1233`、
     `1249-1252`、`1262-1265` 等）结构上永不命中：`KeyboardInterrupt` / `SystemExit` /
     `MemoryError` 都是 `BaseException` 而非 `Exception`，进不了这个分支；于是注释里
     "ValueError 等数据契约异常上抛"也不成立（它们确实被吞掉只打一行）。这是**注释与实现
     不一致**，不是崩溃风险。
- 数字：TOTAL 87.0% → **87.9%**；离线套件 1153 → **1179 项**（全新检出口径 1175 通过 + 4 跳过，
  装齐可选依赖的开发机 1179 全通过 —— 两个口径都实测过）。

### 借鉴（第五个对标源：题型边界与文档纪律）

- **官方题型清单落成快照 + 断言**（`scripts/official_qtypes_0_4_5.json`、
  `tests/test_official_qtype_taxonomy.py` 8 项，源为问卷星官方开源的
  `wjxcom/wjx-ai-kit` v0.4.5）。对外那句"九类题型全覆盖"现在既有出处也有门禁：官方清单共
  **110 种分四档**（stable 12 / advanced 86 / 框架草稿 7 / 创建接口直接拒 5），我们作答的九类
  全部落在 stable 档内，其余 98 种不做也不说成做。
- 最值钱的一条是**两套编号不是一套**：官方 `q_type` 的 1/2 是分页栏与段落说明，而真卷实测
  页面容器 `type` 的 1/2 是填空与多行文本；下拉（3/301 对 7）、量表（3/302 对 5）、
  矩阵（7/70x 对 6）、排序（4/402 对 11）、多空填空（6 对 9）五处全不同。谁照官方码去
  "修正" `src/platforms.py::WJX_TYPE_CODES`，症状是结构对拍在每份问卷上刷假警、甚至把填空题
  当成分页栏跳过 —— 现在这个改动会被测试挡住，而不只是靠注释被读到。
  日期与时间在官方映射里**同样没有数字码**，所以"只探测不作答"是被外部限制卡住，不是漏做。
- **README 的题型数量按口径分别校验**：说工具的必须等于 `QuestionType` 成员数（九），
  说 mock 卷的必须等于卷内真实容器码种数（8）。顺带抓出「工作原理」流程图里还写着
  "探测 8 类题型"（v3.1 加矩阵量表之后就没跟上）—— 已改为九，并写清 mock 那句的 8 是对的。
- **文档纪律只借了黑名单的一半**：对标仓库 `check-docs.js` 那 14 个过程性措辞里，能落到我们
  文档上的只有 session 口吻那几条（"随本轮整改补齐"确实出现在我自己写的缺口表注里，已删）；
  「本轮」在我们这里是"这一份提交"的产品词（`--headless` 下判本轮失败），刻意不进黑名单。
- **门禁脚本退出码分成 0/1/2**（移植它 `CLAUDE.md` 的退出码约定）：口径漂移 = 1，跑不动
  （没有 `coverage.json`、哨兵被删、`ci.yml` 读不到地板、解释器装了两处可选依赖）= 2。
  踩到一个真实的编码坑并在两侧都修：`subprocess(text=True)` 会用 GBK 解码子进程 stderr 直接炸，
  现在显式 `encoding="utf-8"`，脚本也把 stdout 与 stderr 都 reconfigure。
- 数字：TOTAL 仍 **87.9%**（这一轮没动覆盖率）；离线套件 1179 → **1189 项** —— 这 +10 是
  上面那条题型清单契约的 8 项，加上文档口径测试新增的 2 项（不许出现只对一个话轮有意义的话、
  门禁脚本 0/1/2 分工）。全新检出口径 1185 通过 + 4 跳过，装齐可选依赖的开发机 1189 全通过，
  两个口径都实测。

### 界面（第七个对标源：动效层，只借设计语言）

- **`gui/motion.py` + `gui/ticker.py` 两个新模块，各自 100% 覆盖**。设计稿
  `docs/design/DESIGN_motion_primitives.md`。对标 `ibelick/motion-primitives`（33 个
  `components/core/*.tsx`，React + motion + Tailwind）—— 那是网页库，本项目是 Tkinter
  桌面端，**可借的只有时序与分层，没有一行代码可搬**；`spotlight` / `magnetic` / `tilt` /
  `progressive-blur` / `dock` / `morphing-*` 六类明写不做（Tk 没有合成层、3D、模糊，
  控件也不能自由定位，硬做得把整块 UI 改成 Canvas 自绘）。
- 真正的产出不是"更好看"，是**动效第一次能被测试关死**：`tests/test_gui_panels.py`
  原先明写"刻意不构造 `SurveyGUI`，因为它的 `__init__` 会启动动画 after 循环"。现在原语
  是只吃 `dt_ms` 的纯状态机，`MotionTicker` 的 `schedule` 是注入参数，于是假时间轴上
  逐毫秒断言成为可能。钉住的是端点精确（计数不许停在 0.9999）、单调（长跑不许倒着走）、
  改目标不回零、开关关掉第一次 `step()` 就给终值。
- **三个常驻循环收成一个可停摆的心跳**：呼吸灯 80ms / 扫描线 40ms / 光标 530ms 改成按需
  登记，空闲态只剩一个 530ms 的光标心跳，失焦即归零；每个原语带自己的节拍，慢节拍不会被
  30ms 心跳摊薄。异常处理从 `except Exception: pass` 改成"摘掉该原语 + 记一条 WARN"——
  动效静默死掉这件事以前没人知道。
- **折叠卡片顺手还了两笔布局债**：左栏两张卡都是 `expand=True` 在平分页面，权重表一长
  「基本设置」就被顶下去；而卡片本体是一块固定 `-height` 的 Canvas，内容超出**静默裁掉**
  不报错。上一轮把两个长文案复选框各拆成一行之后，「配置文件」整行就是这么消失的。
  现在 `widgets.fit_card()` 让设置卡按内容自然高度收形、不再参与平分，剩下的页面整块给
  表格；再点标题条就把这张卡卷到只剩标题（▾→▸），腾出的高度真的落到表格上。
- 三个只有靠"跑起来看"才抓得到的坑，都补了回归：
  ① 默认时钟写成 `time.monotonic`，它返回**秒**而所有时长是毫秒 —— 补间慢一千倍，
  表现成动画永远不动，而注入假毫秒时钟的用例全绿；现在 `monotonic_ms()` 直接量墙钟。
  ② 只缩画布高度不缩 `expand`，折叠后只剩一个空白框；现在断言隔壁卡片确实拿到空间。
  ③ `pack()` 之后 `winfo_reqheight()` 要等一次 idle 才重算，立刻量会拿到折叠态的 50。
- 同进程构造第二个 `SurveyGUI` 以前会 `TclError: Duplicate element aurora_tab`，被
  `except Exception: pytest.skip` 咽成整模块静默跳过（比红难发现）；元素名是全局的，
  现在撞了就复用，新测试夹具也改成构造失败直接判失败。
- 数字：离线套件 1203 → **1301 项通过**（+98，4 跳过不变）；`gui/motion.py` 276 句、
  `gui/ticker.py` 89 句均 **100%**；`gui/widgets.py` 91% → 93%，`gui/app.py` 76%。
  缺口表待 CI 等价环境（3.13 + 只装 `requirements*`）`--write` 重生成，本机 3.10 口径不落盘。

### 修复（GUI 两处读不出来）

- **选中页签白字白底**：`gui/app.py` 把 `Aurora.TNotebook.Tab` 的选中态配成"蓝底白字"，但布局里的
  `aurora_tab` 是从 clam 克隆的元素，在 Windows 的 vista 主题下不跟随 `background` map 上色 ——
  实际只有 `foreground=white` 生效，于是**当前所在页签整条标签隐形**、未选中的那个反而清楚，
  页签底部那条蓝色选中指示线成了唯一线索。改成选中态取 `primary` 蓝（与指示线同色），
  map 里那条画不出来的 `background` 一并删掉，别再留一条"看着配了其实没生效"的假配置。
- **三处文案被卡片右边缘切掉**：左栏 notebook 只有 ~540px 宽，而「浏览器」那一行把标签 + 下拉 +
  UC 模式 + 隐私开关全 `pack(side=LEFT)` 塞进一行，1120 窗口下实测截成"需 undetected-ch"与
  "🔒 不记"；历史记录工具栏同理，统计文案与三个按钮挤一行，红色"🗑 清理 7 天前"截成"清理 7 天"。
  两个复选框各自成行、用同宽空标签缩进到控件列（沿用各行 `width=13` 标签列的对齐法），
  工具栏改成统计一行、按钮右对齐另起一行。**文案一字未删** —— 被切掉的"历史库 text_answer 写 NULL"
  与"需 undetected-chromedriver"都是用户点之前该知道的前提。
- 验证：改前改后各抓一轮窗口图对拍（`PrintWindow` 离屏抓取，不跟操作系统抢前台焦点），
  两个页签的选中/未选中态都实测过一遍；`ruff` 干净，本机 3.10 venv 全量 **1203 通过 / 4 跳过**。

### 界面（第八个对标源：本地 Web 控制台，第 1~3 步落地）

- 设计稿 `docs/design/DESIGN_webui.md`。对标 `DavidHDev/react-bits`（MIT + Commons Clause，
  可借的只有外观与"按文本/微交互/背景/UI 分四类登记"的目录法，不搬代码）。范围是
  **换宿主不换引擎**：stdlib `ThreadingHTTPServer` + SSE 提供一层浏览器界面，`src/` 一行
  没动 —— "引擎零 tkinter 依赖"这条事实在动手前核实过，它是整个方案的地基。Tk 全程完好，
  删 Tk 的第 7 步按决定推到赛后，于是每一步都是可停的可用的。
- 新增 `webui/{session,service,api,server,weights}.py` + `webui/static/{index.html,
  styles.css,app.js}` + `run_web.py` / `wjx-web` 入口。批次语义仍然只有一份：
  `WebService._run_loop` 把 `RunState` 直接交给 `src.cli.run_batch`，与 CLI、桌面版同一条入口。
- 设计稿 §5「只修三类」的落地：① **输入校验**（份数手输夹到 1~9999、URL 必须带 scheme，
  非法值 400 + 人话错误 —— Tk 手输 `abc` 是未捕获 `TclError`，表现为"点了没反应"）；
  ② **安全边界**（只 bind 回环、每个请求校验 `Host` 与 `Origin` 挡 DNS rebinding、body
  上限、端点一律不接路径：导出=下载、导入=请求体）；③ **日志可见性**（SSE 每客户端一条
  有界订阅，溢出补 `gap` 标记让前端回读 `/api/state` 而不是猜中间状态；30s 寿命上限兜底
  "优雅关闭收不回槽位"—— Windows 上这两件事是分开发生的）。
- **止损点已过**：真浏览器跑完 3 份真实提交。headless Edge 驱动控制台、有窗口的 Edge
  答题，问卷页用 `tests/fixtures/mock_wjx.html` 经本地 HTTP 提供（§5 只放行 http/https
  的 URL）。23 项断言全绿：逐轮日志逐条到达页面、计数与进度、`runs` 收尾 `finished`、
  39 条答案落盘。
- 四条**只有跑起来才抓得到**的（当时离线 1560 项全绿）：
  1. **长跑期间状态条写着「就绪」**。探测 worker 的 `finally` 要先 `driver.quit()`（一到
     两秒），收尾那句 `set_status("就绪")` 于是落在用户点了「开始运行」之后。按钮禁用态
     由 `running` 单独驱动，所以只有这一行文字在说谎 —— 比整块界面都不动更难发现。
     新增 `RunSession.restore_idle_status()`：跑着就不还。
  2. **控制条整块滚出视野**。13 行权重表把文档撑超一屏，进度条、计数、「开始运行」一起
     沉到视口以下 —— 长跑期间要盯的三样全在折叠线下。桌面版把它放在窗口底部是同一个
     理由，改成 `position: sticky`。
  3. **探测完卡片还挂着「未探测」几秒**。`questions` 事件自带 `count` 却只刷表不刷计数，
     要等下一个 `state` 事件才收敛。与「点了没反应」同一类读不出来的状态。
  4. **stderr 被 traceback 糊住**。keep-alive 空闲期被浏览器 RST 时服务端正阻塞在"读下
     一行请求"，异常冒到 `socketserver.handle_error` 就打印整段 traceback —— 而长跑期间
     那块 stderr 是唯一出口，EventSource 每 30s 重连一次会把真信息冲干净。`handle_error`
     现在忽略三种客户端断线（降级到 `logger.debug` 留痕），只此一条连接的声音被咽掉，
     服务本身继续接活。
- 补了本轮**新写却没人走**的两个接缝：`POST /api/weights`（权重表唯一的回写路径，键在
  JSON 里是字符串、内部按 `int` 题号存，不转就整列静默变"没填"、所有题退化成等权重）与
  `build_service` 的那三个 `config_io` 名字（import 失败被咽成 `pass`，仓库里改个名就是
  三个按钮集体变灰 —— 桌面版 `gui/controller.py` 顶部注释记的就是同一件事付过的账）。
- 数字：`webui/` 七个模块 1214 句、**99%**（本机 3.13 口径，7 句未覆盖）；离线套件
  1301 → **1563 项通过**。缺口表已用 CI 等价环境（3.13 + 只装 `requirements*`）`--write`
  重生成：TOTAL 87.9% → **89.0%**、`gui/` 9 个文件 78.1% → **11 个文件 83.5%**
  （`motion`、`ticker` 均 100%）、`gui/app.py` 71.1% → 76.5%。第 8 步的"把这条 E2E
  收进测试套件"还没做 —— 本轮验证是一次性脚本，不是回归网。

### 门禁（补账：动效那一提交把两条阻塞检查跑红了）

- `4d1b549`（GUI 动效层）之后 `gui/widgets.py` 有 **12 条 pyright error**，而 `ci.yml`
  的类型检查是阻塞的、且本仓库明写"没有 baseline、没有豁免"。也就是说那个提交把 CI
  弄红了，本轮动手前重跑门禁才发现。根因是折叠卡片新加的两件事：往 `tk.Canvas` /
  `tk.Frame` 上动态挂 `_card_toggle`（v2.8 纳管 `gui/` 时专门立过规矩：Tkinter 动态属性
  改成类级声明），以及 `content.master.master.master` 这种 `.master` 链 —— 它的类型是
  `Misc | None`，于是 `.pack` 与 `_card_canvas` 全部读不出来。
- 修法沿用该文件自己的先例：`CardFrame` 补 `_card_toggle` 声明，另加 `CardCanvas` /
  `CardContent` 两个各只有一行声明的子类；`.master` 链收进 `_card_of()`，结构被改动时
  只有这一处会响，而不是某个控件静默少一个属性。**测试与调用点一行没改。**
- README 的覆盖率块同步补账：`--check` 在 CI 等价环境里红四行（87.9/78.1/9 个文件/
  `app.py` 71.1%），全部来自动效提交欠下的那次"`--write` 待重生成"。已在钉死的口径下
  重跑 `--write`，不是手改数字。
- `webui/` 与 `run_web.py` 一并纳入类型门禁：进来之前先量过，1214 句 **0 error**，
  只有 8 条"随环境变成冗余"的 `# type: ignore` —— 正是 `pyrightconfig.json` 注释里
  点名过的陷阱（`qr_utils` 当年为此改用 importlib）。全部删掉而不是留着豁免：导出/
  另存默认那两处改成 `_save_ready()` **返回函数本身**，于是"检查说可以、调用时又是
  `None`"这种错位在结构上不存在。`SCOPED_PATHS` 与 CONTRIBUTING 的门禁表同步。
- 五条门禁在 CI 等价环境（3.13 + 只装 `requirements*`）全绿：ruff、`npx pyright` 0/0、
  离线 1536 通过 / 3 跳过（三条都是可选依赖：opencv ×2、openpyxl ×1）、覆盖率地板
  89.03% ≥ 70、`readme_coverage --check`、浏览器 E2E `ran=25 skipped=0`。

### 界面（第八个对标源：权重解析先对拍、再共用 —— 步骤 4）

- 桌面版 `gui/weight_panel.build_weight_config` 那 173 行与 `webui/weights.parse_weights`
  合并成 **`src/weight_text.parse_weight_texts`** 一份。合并前逐题型对拍（
  `tests/test_weight_parser_parity.py`），抓到三条**只有两份独立实现才会暴露**的问题：
  1. **锚点整份缺失** —— webui 那份写 `q.get("anchor")`，而探测输出的题目 dict 根本没有
     这个键，于是它产出的配置一条锚点都没有。题号只是"保存时这道题在第几格"的遗迹，
     问卷中间插一题就整份错位，而错位是静默的（选项数恰好还来得及）。
  2. 矩阵**空行号被接受** —— `:0.1,0.3` 会写成 `{"": [...]}`。
  3. 结尾**多打一个 `|`** 会毁掉整份行权重（桌面版是跳过空段）。
  先共用再对拍的话，这三条一条都看不见 —— 这就是设计稿 §10 当初把它排在"抽取"之前的全部理由。
- 三条语义按对拍结果定（统一到 webui 那份）：`type` 写 `normalize_question_type` 的
  **存储名**（探测输出 `matrix_single` 时导出落 `matrix`）；量表**格式错也只保留结构**、
  不再整题丢弃 —— 桌面版在"含负数"那条分支的注释里自己写着"整条 continue 掉会让量表
  退化成连级数都不知道"，却在格式错分支违反了它；`scale_min` **恒写**。
- `scale_min` 恒写牵出一条必须一起改的：`config_io` 的长度校验按 `scale_max - scale_min + 1`
  反推，而两边原来都把 `scale` 当**个数**算长度。于是 0~10 这类量表要么被丢掉下限
  （桌面版 `if smin:` 恰好让校验没话说），要么被写成"10 格权重配 11 格期望"——
  **界面自己产出的配置被自己的校验拒收**。现在统一按等级数算（`scale_levels()`），
  0 起评与 2~10 起评都实测过。
- 对拍测试换了角色：两份合成一份之后再比函数就是自己等于自己。它现在比的是**两个宿主的
  接线** —— 桌面版从 `tk.StringVar` 取文本、警告走 `log()`，webui 从 `session.weight_texts`
  取、警告走 `session.log` —— cfg 与**说出来的话**逐条一起断言（后者更隐蔽：一个界面告诉
  用户"这行没生效"、另一个不说）。
- 顺带删掉随合并失去调用方的 `_weights_reject_reason`（连同 `math` 导入），
  以及"为什么在表面层就拒负数"那段理由 —— 它搬到了共用模块里。
- 一条**两边共有**的缺口因此暴露：`matrix_scale` 是探测真会输出的类型（`src/detection.py`），
  却不在任何一边的矩阵分支、也不在别名表里，于是这类题的行权重**永远填不进去**。
  两个宿主同此一致，所以对拍抓不到它 —— 已登记 README 已知缺口，修它要先验制作答侧是否
  真按 `row_weights` 消费这类题（那是答卷分布，不是界面）。
- 数字：解析契约 34 项 + 宿主对拍 48 项；桌面版 9 条断言随文案与量表取舍更新（逐条核过
  是文案/结构差异，不是行为回归）；离线套件 1564 → **1614 通过**，ruff 与 pyright 全 0。

### 门禁与口径（webui 纳进覆盖率；上一条提交里有个结论写过头了）

- `ci.yml` 的 `--cov` 一直是 `src + gui`，于是步骤 1~3 新写的 `webui/`（1214 句）
  **整块落在覆盖率门禁之外** —— 测试在跑、数字在涨，但没有任何东西盯着它。现在三个包
  一起量：`webui/` 实测 **99.7%**（1085 句剩 3 行），TOTAL 89.1% → **90.5%**；
  地板按"只许上调"的规矩不动。
- 这次漂移本身不会报警，所以补了 `test_the_coverage_scope_is_one_list_not_two`：
  `ci.yml` 的 `--cov` 名单必须等于 `readme_coverage.PACKAGES`。README 与 CONTRIBUTING 里
  手抄的那条测量命令也改成由 `PACKAGES` 生成 —— "加一个包要同时改四处、而漏掉那处只会让
  门禁安静地少量一块"正是下一次漂移的样子。
- **上一条提交把 `matrix_scale` 那条缺口写过头了**：我写的是"行权重永远填不进去、
  静默丢弃"。查完作答链路之后的事实是 —— 这类题读的是**档位 `weights`**、不看
  `row_weights`，所以写 `0.2,0.3,0.3,0.1,0.1` 是**通的**、真的影响分布；只有写
  `1:... | 2:...`（逐行）会被拒。README 已改成"能力边界"的说法。顺带把"它的 rows 是
  提交槽名 `fid` 而不是行号"写进 `src/weight_text.MATRIX_LIKE_TYPES` 的注释：并进
  `MATRIX_TYPES` 只会得到"界面填得进、分布一动不动"那种更难发现的失效，注释得替下一个人
  挡住这一步。
- 查这条时量到两处**真的**显示缺陷，都修了：
  1. `matrix_scale` 那一行在两个界面都读不出来 —— 桌面版胶囊退化成 `MATR`、规模列显示
     `0`，webui 是 `其它 / 0`。各自登记了"矩量"与"2行 × 5列"。
  2. 桌面版表格预填把 `scale` 当**个数**用（`gui/weight_panel.py:230`），于是 0~10 量表
     每次另存都触发一条"个数与级数不符"的补齐警告 —— 这是步骤 4 修在解析侧的同一个 bug 的
     **第二份副本**，现在两边都走 `scale_levels()`。
- `webui/weights.scale_label` 里的 `int(q.get("scale_min", 1) or 1)` 会把 0 起评显示成
  `1~10`：`or` 本想兜 `None`，顺手把 `0` 也吞了。改成 `_int_or()`。
- 数字：离线 1618 通过；ruff / pyright 全 0；五条门禁在 CI 等价环境
  （3.13 + 只装 `requirements*`）复跑全绿。

### 界面（第八个对标源：历史 Tab —— 步骤 5）

- webui 加了一栏「📜 历史记录」：批次列表（ID / 开始 / 状态 / 份数 / ✓✕ / 问卷）、
  点一批出逐题明细、两个 CSV 导出、以及两步式「清理 7 天前」。页面顶部因此有了
  视图切换（运行 / 历史），与桌面版的页签同形。
- 后端五个路由：`GET /api/history/runs|answers|export`、`POST /api/history/purge`、
  `POST /api/history/refresh`。refresh 是跑起来之后补的：没有它，前端"刷新批次"只能
  退回 `/api/state`，把整张权重表再传一遍，而那和刚跑完的几批毫无关系。
- 清理做成**两步式一次性凭据**（预览发 token、确认交回 token）。桌面版用 messagebox，
  Web 这边没有可靠的模态原语（重复的 `window.confirm` 会被浏览器拦，而它也不阻塞 SSE）。
  关键是**请求里没有"删多少 / 删哪几天"这类参数** —— 范围由服务端定，客户端只能选择
  确认或取消，篡改请求体换不掉删除范围。token 用掉即废：重放会触发二次删除，而第二次
  删的是"这之后又满 7 天"的那批，症状要很久才发现。被拒的旧 token 不动当前待确认那张
  （两个标签页各点一次清理是很自然的动作）。
- `count_runs_older_than` 与 `purge_old` 共用同一句 `_PURGE_WHERE`：确认框报的数字和
  真删掉的数量若来自两处 SQL，"说好 3 条、实际删 5 条"这种话就说得出口，而那是不可逆
  删除。这条契约有测试钉住。
- 两个 CSV 走上一个提交抽出的 `src/history_export`，BOM 也带着 —— 少一个 BOM，
  Excel 双击打开就是一屏乱码。
- 三条**只有跑起来才抓得到**的（当时离线 1650 项全绿）：
  1. **`hidden` 属性根本没隐藏任何东西**。`.layout` / `.history` 自带 `display: grid`，
     作者样式压过 UA 的 `[hidden] { display: none }`，于是切到历史视图之后运行视图还
     留在屏幕上。补一条 `[hidden] { display: none !important }`。
  2. **sticky 控制栏把最后一行压成死区**。文档只比视口高一点点的时候，最后一批（以及
     权重表最后一行）**永远**在控制栏底下点不到 —— Selenium 直接抛
     `ElementClickInterceptedException`，人肉去点是一样的。改成 body 不滚、`main` 自己滚，
     控制栏是实打实的最后一格，谁也不会被它盖住。
  3. 题型列 72px 把 `matrix_multi` 截成 `matrix_mul` —— 而那正是最需要看清的一格。
- 明细的题型列显示库里存的**存储名**（`single` / `matrix_multi`），与桌面版 Treeview、
  导出的 CSV 三方一致。一开始我按中文标签写断言 —— 是我想当然，不是代码错。
- 又踩到并修掉一个测试基座的坑：`make_service` 用白名单读 kwargs
  （`params = dict(save=kw.get("save"), ...)`），传不在名单里的键会被**静默丢弃**。
  我把 `history_db_cls` 传进去之后，测试以为拿到了注入的真库、实际用的是刚建好的空库，
  12 条用例全绿而什么都没测。改成"透传 + 未知参数直接 `TypeError`"，并跑通该文件全部
  既有调用点。
- 数字：新增 37 项（历史导出 12 + webui 后端与降级 20 + 宿主对拍/表格 5）；离线
  1618 → **1655 通过**；ruff / pyright 全 0；`webui/` 98.7%（新写的降级分支一开始
  有 20 行没人走，补了五条"库坏掉"的用例才落定）；浏览器 E2E **39 项断言全绿**
  （含历史视图的切换、明细、导出回执、清理预览不许真删）。

### 界面（第八个对标源：确认反向通道与断点续传 —— 步骤 6）

- 新增 `webui/confirm.py`：一条 SSE 出去、一个 `POST /api/confirm` 回来的问答通道。
  **引擎侧签名与桌面版逐字相同**（`(title, message) -> bool`），所以
  `_apply_resumable_run` 一行都没改 —— 换掉的只是"这个 bool 从哪来"。
- 它修掉的是一个静默缺陷：纯 webui 进程里默认确认走 `src.dialogs.popup_confirm`，
  而没人注册宿主，它**恒为 `False`**。于是"检测到上次未完成的批次"这个问题被
  静默答成取消 —— 症状是"我明明有没跑完的批次，怎么又从第 1 份开始了"，
  而且日志里那句"已忽略上次中断批次"看起来像是用户自己选的。
- 对话框的内容**只活在 `snapshot()["confirms"]` 里**，前端只渲染快照、不另存一份问题。
  所以断线重连、刷新页面、超时自动撤下全都收敛到同一个状态，不需要额外的
  "关掉对话框"事件（设计稿 §8 原本预留了一个 `confirm` 事件，这里改成 state 的字段，
  理由就是不留第二份真相）。
- 三条时序性质各有用例（真线程 + 短超时，不抽走时钟 —— 这条通道的全部内容就是时序）：
  - 等不到答案按最保守的办（不续传）；
  - **超时之后才到达的答案作废** —— 人 125 秒点"继续"，而批次在第 120 秒已经从
    第 1 份开跑了，这时候让答案生效等于往一个正在跑的批次里改续传起点；
  - 收尾时 `cancel_all()` 叫醒等待者。`server.shutdown()` 不 join 请求线程，
    不叫醒的话那条线程要干等到超时才放行。
  - 外加：同一个确认答两次不生效、过期 id 答不进去（回 400 而不是静默成功 ——
    "答了但没生效"与"答了且生效"在用户看来完全一样，只有批次从第 1 份开跑之后才露馅）。
- 实景验证走真浏览器：预置一条 `interrupted` 且只差 1 份的批次，另起一个控制台，
  点「开始运行」→ 对话框真的弹出来 → 点「确定」→ 日志出现"断点续传启动：从第 3 份"、
  只补跑那一份、答完对话框自己撤下。截图 `06_confirm.png`。
- 顺带堵一个键盘洞：模态框挡住了鼠标但挡不住 `document` 上的快捷键监听，
  确认框开着时按 Ctrl+Enter 会再发一次"开始运行"、再问一次确认。加了 `open` 判断。
- 数字：新增 17 项；全套 1655 → **1672 项**（"离线"这个标签当时用错了 —— 1672 里含
  25 项 integration，离线可跑的那部分是 1647）；ruff / pyright 全 0；
  浏览器 E2E 两相 **46 项断言全绿**（第一相 39 项是原有的长跑 + 历史栏，
  第二相 7 项是这次的真确认往返）。

### 界面（第八个对标源：E2E 进套件 + 两宿主对拍 —— 步骤 8）

- 新增 `tests/test_webui_e2e.py` 8 项（integration）：真服务、真回环端口、真
  headless Edge、真 `EventSource` —— 替身只有 driver 工厂与探测/答题两处。设计稿 §9
  那句"前端 gate 有两条，`node --check` 只是第一条"到这里才补齐第二条：需要它的理由
  和 v3.0 那 4 条一模一样 —— 语法合法、Python 全绿、界面上不成立。
- 新增 `tests/test_host_parity.py` 4 项（离线，进阻塞门禁）：同一套表单值分别打到
  Tk 的 `_on_start` 与 webui 的 `start_run`，比的是**交给 `run_batch` 的那份东西**：
  位置参数、关键字集合（宿主标签是唯一允许的例外，明写成例外）、`RunState` 八个字段、
  以及权重表 → `weight_config_snapshot` 整条。宿主对跑批的全部责任就是填好这份东西，
  而它出错的样子是"两个界面跑出来的分布不一样"，没有任何一处会红。
- **抓到四条，前两条是真缺陷**：
  1. `emit("state", snapshot())` **漏号**：实参先求值，广播出去的载荷带着*取号之前*的
     rev，于是它和一份"在处理线程里早读好、晚一步才送到浏览器"的 HTTP 响应同号；
     前端只认号更大的，新事件被旧响应挤掉。症状是点「探测题目」之后权重表整块不出现，
     日志却写着探测成功 —— 而离线测试两边读的都是同一个 `snapshot()`，永远看不出分叉。
     修在 `webui/session.py`：新增 `emit_state()`，号与内容在同一次加锁里定下来，
     原来四处 `emit("state", snapshot())` 全部改走它。回归测试钉的是"一份在途响应
     与紧随其后的事件不许同号"（旧写法实测 `0 / 0 / 1`，新写法 `1 / 2 / 2`）。
  2. **历史栏在批次结束后不作废**：`runsLoaded` 一旦为真就再也不重拉，停在历史栏上
     刷新批次的人看到的永远是上一批 —— 桌面版是在 `on_run_finished` 里顺手刷的，
     这一条属于 parity 漏项。修在 `app.js`：`running` 由真变假的那一次渲染作废列表，
     并且只有当前正停在历史视图时才重拉（换视图再拉，不白传）。
  3. **替身不够真**，两条都是：假引擎不写 `answers`，明细面板因此永远"无明细"，
     而点批次那一行是它唯一的入口 —— 必须照 `question_stage` 写它写的那几行，
     连 `--no-record-text` 下该留 NULL 的填空题一起写，"NULL 不许印成字面 `None`"
     那句断言从此才有对象可查；假引擎也不轮询 `stop_check`，于是浏览器里那颗
     「停止」按钮测到的只是"按钮变灰了"。补上之后新增的那一条把 worker 按在
     第 1 轮与第 2 轮之间、人在页面上按停止再放行，钉住轮边界语义（`src/cli.py:724`
     那条一样的判据）、剩下两份不交出去（`1 / 3`）、收尾落库必须是 `interrupted`
     —— 标成 `finished` 的那批永远续传不了。反向验过：把页面上那一下点击删掉，
     这条立刻红（成功 3）。
- 顺带同一类：`set_weight_texts` 原来只改字典不发事件（等于第 1 条的另一种形态），
  现在写完广播整份快照。
- 数字：新增 14 项（E2E 8 + 对拍 4 + 会话回归 2）；离线套件 1647 → **1653 项**
  （CI 等价口径 `.venv-ci313`：1650 通过 + 3 跳过，跳过的仍是 opencv / openpyxl 那三条）、
  integration 25 → **33 项**，`scripts/e2e_gate.py` 数到 `ran=33 skipped=0`；
  TOTAL 90.7% → **91.1%**，`gui/app.py` 76.5% → **80.5%**（对拍把真窗口接进了跑批路径），
  `webui/` 99.1% 不变（1258 → 1270 句）；ruff / pyright 全 0。
  这 8 项 E2E 在 `.venv-ci313` 连跑四遍 **10.4~10.5 秒全绿**，加上原有 25 项的整套
  integration 连跑三遍全绿。
- **一条没复现到的红**：第一次在 `.venv-ci313` 跑整套 integration 时报 `1 failed`
  （命令行里紧挨着它跑过 `npx pyright`，CPU 正被占满），此后 9 次重跑 —— 整套 3 遍、
  新文件 4 遍、原有 `test_e2e_integration.py` 单独 2 遍 —— 全绿，`--tb` 也没再抓到名字。
  **机制八成是同一个**：那条竞态后来查明了（`finish_run` 没有推送通道，见「修复」一节），
  而当时那次红也落在"跑完一批之后按钮该回来"这一类断言上 —— 但**没拿到名字就没法断言**，
  当时那批用例里连停止那条都还没写。写在这里是为了记住结论：该去装取证，而不是再跑几遍。

## [3.3.0] - 2026-09-23

v3 第二程：**让工具知道自己哪里没做到，并把最后一下交回给人**。三个批次一起定版
（提交标题里的前缀就是归属：`v3.1-dev` 的探测自我体检与提交前判据、`v3.2` 的作答内容
真实性、`v3.3` 的作答回执与人工提交）—— 没有为前两个批次单开小节，因为它们当时
`src.__version__` 与 `pyproject` 都还锁在 3.0.0，把没升的版本号写成"已发布"是虚构发布。

这一程新起的判据都守同一句取舍：**允许说话的有四处**（结构对拍、整页形态、协议框、
逐题作答回执），**允许拦下不提交的只有一处** —— "平台标了必答、而我们整份流程根本没
探测到这道题"那种零歧义事实。理由每条正文里都写了：拦错一次就是一单本来能交出去的
问卷被判失败，而少说一句只是少一句提示。

真浏览器 E2E 在这一程抓到 2 条离线全绿的缺陷（协议框同一个框被数成两处、
`strptime("%H:%M")` 把裸时刻的日期填成 1900-01-01），条目从 14 项长到 **25 项**；
离线套件 742 → **1107 项**。

### 新增

- **结构对拍：探测结果 ↔ 平台自报的题目结构**（`src/crosscheck.py`、
  `src/detection.py::detect_platform_questions`、`src/platforms.py::WJX_TYPE_CODES`，接线在
  `src/pipeline.py::_answer_current_page`）。
  要补的是"探测发现自己判错了"这条路：`detect_questions` 从控件形状反推题型，而权重锚定的
  `question_signature` 用的就是这份探测结果 —— 判错时签名跟着错，锚点比对一路放行，逐题作答
  又照着同一个错结果点控件，症状一路延后到「提交后平台说该题未答」，日志里看不出从哪步开始错。
  问卷星在题目容器上明写着题号与题型码（真卷形态
  `<div id="divN" class="field" topic="N" type="C">`），那是一条独立于我们逻辑的读数，拿它来比。
  三条契约：① **只提示、不拦停、不改作答**，码表未收录的码（8 / 10…）不参与题型比对；
  ② **没有平台信号就彻底静默** —— 模板不标 `topic` 不是我们的探测错了，用假警训练用户忽略提示
  比少一个诊断糟得多；③ 同一句提示每进程只印一次（分页每页都要对拍、一批又跑十几份）。
  对拍与 `detect_questions` **共用** `pageHidden` 分页过滤（抽成 `_PAGE_HIDDEN_JS`）：
  两边分页口径不一致时，每份分页问卷都会刷一堆"平台有 Q9 我们没探测到"的假警。
- **码表来源是实测，不是抄文档**：2026-09-22 在一份真问卷（15 题，覆盖题型码
  1/2/3/4/5/6/7/9/11）上把容器属性与容器内真实形状逐题对过。同一份卷上跑对拍，
  **7 道出声**：Q7/Q8/Q9（矩阵量表被判成 `scale`）、Q10（量表被判成 `text`）、
  Q14（多空填空被判成 `scale`）5 道题型不符，Q12（排序题）、Q15（日期题）2 道整题没探测到。
  这些是真卷上现存的探测缺口，本条只负责把它们说出来，修复另计。
- 离线契约测试 `tests/test_crosscheck.py` 32 项（平台读数的畸形输入免疫、三类差异各自出声、
  未知码静默、无信号静默、去重）；浏览器 E2E 加 1 项：fixture 按真卷形态补上 `topic`/`type`
  后，要求读数齐且**对拍零提示** —— 探测判对时不许出声，是这条功能的另一半。
- **提交前完整度自检**（`src/completeness.py`，接线在 `pipeline` 的 Step 7.5，点提交之前）。
  平台对必答题的拦截本来发生在**点提交之后**（弹一句"第 N 题未答"），本工具那时候的样子是
  提交返回失败 / unknown，再从日志里猜是哪一题。而"某道题我们整份流程压根没探测到"
  （真卷上的排序题、日期题就是这样）是**注定被拦**的一次提交：白点一次，还留下一条
  看不懂原因的失败。这一步把这种题挑出来，直接判本轮失败并说出题号。
  判据只收一种零歧义事实：**平台标了 `req` 且题号不在"整份探测到的题号并集"里** → 我们必定没答
  → 平台必定拦。探测到了但题型判错（矩阵量表被判成 `scale` 那一类）**不归它管** —— 那种判定要靠
  "已答扫描"，而已答扫描读的是同一套可能判错的结构，拿它当判据等于让错的判定自己给自己背书。
  两条降级都是同一句话"宁可少拦，不能拦错"：拿不到平台结构 → 照常提交；容器没有 `req` 属性 →
  视为不必答。被跳题 / 互斥逻辑藏起来的题在 JS 侧就不读出来（那种题平台本来不要求答）。
  跨页口径：判据用的是逐页**并集** `detected_all`，只看最后一页会把前面几页答过的必答题误判成漏答。
  测试：`tests/test_completeness.py` 13 项离线 + `test_pipeline_core.py` 加 5 项接线
  （含两页并集、"无信号不拦"、"非必答不拦"、对拍看本页 / 自检看整卷）+ E2E 1 项
  （真 DOM 上文件上传题探测不到、而平台标 `req=1` → 缺口正好是那一题；没标 `req`
  与 `req=""` 的题各占一条反例，确保"拦错"这件事不会发生）。

- **新增题型：矩阵量表 `matrix_scale`**（`src/detection.py` 5c 节、`interactions/_scripts.py::
  fill_matrix_scale_script`、`answering_v2`、`question_stage`、`models` 题型表、`platforms` 码表）。
  问卷星的 `type=6` 同时覆盖三种形态：矩阵单选 / 多选（格子里是 radio/checkbox，v3.0 已支持）
  与**矩阵量表**（格子里是一排 `<a dval="1..5">`，容器 `table.matrix-rating`）。真卷上那 3 道
  矩阵量表原先被判成"一个 4 级量表"——因为容器 class 含 `rating`，被量表分支先抢走了。
  两条判据按一手 DOM 事实写：行是 `tr[tp="d"][fid]`，**`fid` 就是这一行的提交槽名**（平台自己标的，
  不用猜行号；5c 只在题型还是 `scale` 时才抢回来，别的人为判定的题型不动它）；格子是行内的
  `a[dval]`。实测点击**同步**写回 `input[name=fid]`，所以填充脚本点完当场回读每个槽，
  对不上就返回 False —— 不交一份"看起来点了"的量表。
- **量表兼容 `ul.modlen*` 形态 + 填空不再捡隐藏框**（同一处真卷缺陷的两半，Q10）。
  平台把评分条渲染成 `ul.modlen5`、每级一个 `<a>`，既没有隐藏 radio 也没有数字文本，
  原先的"数格子"规则数不到它 → 级数算不出 → 而它旁边那 5 个 `display:none` 的
  `textarea.wjxui-textage` 标注框被填空分支当成"填空题"捡走了。现在：`modlen` 列表的 li 数
  即级数；填空探测只认**可见**控件（`offsetParent === null` 一律跳过 —— 量表/矩阵的存储框
  全是这种）。两处必须一起改：只加后者会把这题从"判错型"变成"整题失踪"，反而更糟。
- **补漏轮：完整度自检拦下之后，把人工接进来**（CLI `--rescue-gaps`，默认关；
  `src/pipeline_stages/gap_rescue.py`，接线在 `pipeline` Step 7.5 判出缺口之后）。
  上一条自检只做对了一半 —— 它拦住了一次注定被必填挡下的提交，却也把一种**本来还能救**
  的提交一起判死了：必答题我们探测不到，**坐在屏幕前的人看得懂**，那道题他点两下就答完
  了。开关打开后的顺序是：说清楚缺哪几题（原来那行 `describe_gap` 保留，不取代）→
  把第一道缺口题滚进视野 → 挂上人工介入锁等（上限 `GAP_HOLD_TIMEOUT=300s`，每 2s 复检
  一次，每 20s 报一行进度）→ **只有复检空了才点提交**。等不到 / 超时 / `--headless`
  （窗口里没有可补答的人）→ 维持原判失败，**不新增第三种结果**。
  复检为什么不能只重跑 `detect_questions`：缺口题按定义就不在我们的探测结果里，人工补完
  再探测一遍照样看不见 —— 只重跑探测的复检永远不会变空，"等人工"就等成了形式。所以复检
  额外把"页面上现在读得到值的题号"并进来当证据（`detect_answered_questions` 读的是提交用
  的存储字段 `input[name=qN]`，不是我们的控件假设）。两种证据都只能让缺口**变小**，
  `unanswered_required` 的判据一个字没改；复检自身读不到就按"没有新证据"处理。
  三条不变量：① 停止优先于提交 —— 等待期间 `stop_check` 一置位就抛
  `SubmissionAborted`，半补的问卷不会被交出去，锁在 `finally` 里必还（锁不还是整批挂死）；
  ② 人工介入锁在等待期间处于 holding，外部任何超时判断照既有契约给它让路；
  ③ 刻意**不做**"按一下回车由人宣布补好了"那种放行 —— 那等于把判定权交给一句口令，
  而这一步要的是"我们确实看得见那道题有值"。代答更不是选项（见 README「不做」表）。
  测试：`tests/test_gap_rescue.py` 12 项（三个出口各自出声、锁的生命周期、滚动的降级、
  复检异常不许咽掉）+ `tests/test_pipeline_core.py` 加 9 项接线（默认关一次都不等、
  复检空了才提交、人工没补齐维持判失败、停止不提交、无头跳过等待、复检把已答证据算进来）
  + CLI 三处 5 项（`parse_args` 默认值、`main → run_batch`、`run_batch → run_one_submission`
  的透传 —— "算了却没传"是这个仓库反复付过账的缺陷形态）。
  另改一处既有断言：`test_run_one_submission_never_retries_a_successful_core` 钉的是
  `run_one_submission → _do_one_submission_core` 的**精确关键字表**，新增参数必须进那份
  清单，否则补漏开关又会安静地不生效（正是这条测试要防的形状）。

- **`--start-at`：预约开跑**（CLI，`src/cli.py::_start_at` / `_sleep_until`）。
  要在某个整点开始交卷的需求一直存在（活动 08:00 开放、早高峰前跑完），此前的做法是把
  机器摆在那儿手动掐点。这里只承诺一句话：**不早于 T**。刻意**不做**的另一半才是要点
  —— 不做时钟同步、不预留"提前加载页面待命"的余量、不在到点前 re-navigate 去抢开闸瞬间：
  第一次 `driver.get` 就是 T 之后的第一件事，与"一次真实提交"的形状完全一致。
  实现上等待放在 `main()` 里所有校验之后、`run_batch` 之前，于是三条性质是**结构性**成立
  而不是另外维护计数器：坏配置在启动那一刻就红（不会让人等三小时后才发现白等）、等待期间
  浏览器根本不启动（`--profile-dir` 不会被长期锁住）、`--max-total-time` 天然从 T 起算
  （那条上限的计时本来就在 `run_batch` 里开始）。
  切片睡（`_START_AT_SLICE=1s`）而不是一发 `sleep(剩余)`：预约动辄几小时，一发的 sleep
  期间 Ctrl+C 要等这一觉睡完才生效，而"到点之前先取消"正是等待期唯一会被做的事。
  进度行每 60s 一条（每秒一条会把日志埋掉）。被中断时以非零码退出且一份都不提交 ——
  CLI 常被 cron 调，退出 0 会说谎。
  解析口径：`'YYYY-MM-DD HH:MM[:SS]'` / `'YYYY-MM-DDTHH:MM'` / `'YYYY-MM-DD'` /
  `'HH:MM[:SS]'`；只给时刻 = 今天这个点，点已过则顺延到明天（这是这种写法的通常意思，
  报错反而是添乱），带日期而已经过去 → `ArgumentTypeError` → 退出码 2（与 `--config`
  校验不通过同一类"参数就没收"的口径）。不猜相对量词、不猜时区、不猜"下一个工作日"。
  与 `--url-file`（整个队列只预约一次）与 `--resume` 都不互斥；GUI 不给这个开关，
  理由与队列/时限同一条（README「不做」表已把那句改成含预约）。
  测试：`tests/test_runtime_forms.py` 加 23 项 —— 五种形态各自解析、裸时刻顺延、
  过去的时间点被拒、`parse_args` 对坏值退 2、`_sleep_until` 的切片/进度/到点即止/
  Ctrl+C 不被吃掉（假时钟把 sleep 变成推进 `now`，于是一场三小时的预约在几毫秒内跑完），
  以及 `main()` 的顺序契约（等待必须先于 `run_batch`、队列只等一次、不给开关就一次都不进
  等待、等待中被中断不跑批次）。顺手抓到一个真缺陷：`strptime("%H:%M")` 把日期填成
  **1900-01-01**，不换成今天的话任何"裸时刻"都判成已经过去。

- **整页形态诊断：一道题都没探测到时先分清原因**（`detection.mobile_layout_notice`，
  接线在 `pipeline._answer_current_page` 的 Step 5 空结果分支）。
  要补的是"一句话把责任指错地方"：一份移动端投放（jQuery-Mobile 模板）的问卷交进来，
  `detect_questions` 认不出任何题（探测入口是 `#fieldset1` / `input[name=qN]` 那套 PC 约定），
  日志只有「探测不到题目 → 整批失败」。这句话把矛头指向我们自己的适配质量与用户的网络，
  而真正的原因只是**链接给错了** —— 换 PC 版地址立刻有解，等改版没有解。同一个形状此前已由
  `platforms.unsupported_url_notice`（认不出域名）说过一次，所以这是同一个家族：
  **只提示、不拦停、判定一字不改**。
  判据收到最窄才敢说：只在 (a) 本页一道题都没探测到 **且** (b) jQM 独有的控件类
  （`.ui-input-text` / `.ui-radio` / `.ui-checkbox`，常量在
  `platforms.WJX_MOBILE_LAYOUT_SELECTORS`）成规模命中（≥3 处）时出声。
  **`.field` 被刻意排除在触发条件之外** —— 问卷星 PC 端模板的题目容器就写着 `class="field"`
  （真卷实测 `<div id="divN" class="field" topic="N">`），拿它判断会在本来跑得好的问卷上
  到处误报，而假警的代价是这句真话从此没人看。读数拿不到（None / 空串 / 被页面改写）同样
  沉默：没有信号不等于有缺口。同一句话每进程只印一次（一批 17 份每份都会走到这里）。
  明确**不做**的两件事写进了 README「不在本工具范围内」：不实现移动端作答，也不给作答路径
  加第二套选择器 —— 那等于把"本工具只跑 PC 形态"这条边界悄悄挪掉，而它是写在 README 里的承诺。
  测试：`tests/test_mobile_layout.py` 17 项（触发条件只有 `ui-*`、`.field` 不许进那张表、
  门槛边界 2/3、九种读不到或不够规模的读数各自沉默、探针异常退化成"没说"、Ctrl+C 仍上抛、进程级去重）
  + `tests/test_pipeline_core.py` 加 3 项接线（空结果时出声且判定不变、有题时根本不调探针、
  用**真**探针跑一遍恒真页面要求一字不说 —— "只提示"的另一半就是"不许瞎报"）。

- **README 的覆盖率口径改成生成物**（`scripts/readme_coverage.py`、`scripts/coverage_gaps.json`、
  `tests/test_doc_consistency.py`，CI 多一步 `--check`）。要补的是"口径同步"这条重复劳动本身：
  2026-09-22 一天里发过两次标题为「README / CHANGELOG / ci.yml 口径同步」的提交，只为把同一组
  百分比抄到三处，而且缺口理由散在正文里，改代码的人不知道该同步哪几行。现在数字的唯一来源是
  `coverage.json`（CI 跑测试那步顺手产出），`--write` 重写 README 的生成块，`--check` 当门禁；
  地板 `--cov-fail-under` 反过来由 `ci.yml` 供给 README，**手写的覆盖率数字只剩地板那一处**。
  三条设计：
  ① **数字按容差比、清单按精确比** —— 批次循环里有 `random` 分支，同一环境两次实测
  `src/answering_v2.py` 是 92.1% / 94.2%（TOTAL 差 0.08pp），精确串比对会随机变红。故百分比容忍
  0.2pp、行数容忍 6 行，而缺口清单的模块**增删改名**是硬失败。
  ② **低覆盖必须登记理由**（对标 `wjx-ai-kit` 的 capability-matrix：`intentional-gap` 的 reason
  留空即红），并且反向要求"低于 60% 又没登记的模块"直接失败。上线当天就抓到两条 README 里
  从没有过的：`src/browser/__init__.py` 52.2%（`create_driver` 的 edge/chrome 分发与
  `cleanup_browser_state` 整段没有替身）、`src/interactions/choices.py` 58.8%（三个
  `@js_execute_retry` 包装函数的 `execute_script` 那行离线一次都没执行）。**只登记，未修复。**
  ③ **只在 3.13 那条 leg 上比** —— 3.10 本机量不到，拿没量过的环境断言"数字必须等于 3.13 实测"
  等于把口径差异伪装成缺陷。`--write` 还会拒绝装了 `opencv-python` / `undetected_chromedriver`
  的解释器（开发机口径实测比 CI 高约 0.2pp，v3.2 复量：`src/` +0.1、`gui/` +0.6，
  两个可选项各自改变一侧的分支走向。放任它写就会把口径悄悄换掉），确要如此用 `--force-env`。
  顺带说实三句此前不实的话：`gui/` 是 **9** 个文件不是 8 个（合计行现在由脚本数）；
  正文抄来的 674 passed / 75.6% 在本轮就已过期（实测 740 passed + 2 skipped / 76.3%）；
  「离线覆盖率不等于验证过」那句保留。
  测试：`tests/test_doc_consistency.py` 16 项 —— 哨兵在位、生成块之外不许再出现一位小数的百分比
  或"剩 N 行"、清单指向的模块与契约测试文件必须真实存在、reason 非空、地板能从 `ci.yml` 读到且不低于 70。

- **一份问卷 = 一个人**（`src/persona.py`，v3.2 作答内容真实性第一件）。
  要补的是"每一格单看都合法、连起来是个不存在的人"这类缺陷 —— 它过得了长度正则、
  过得了平台校验，只有跨字段比对才能发现，所以此前的四个各自随机的池子（姓名 /
  手机 / 邮箱 / 地址）必须换成一份画像的派生值。
  一次抽签定：地区（按省级人口粗权重）→ 性别 → 年龄段 → 学历 → 职业 → 收入 → 婚姻 →
  子女，之后
  - **身份证**：前 6 位就是画像那个「省码 + 省内市级序号」，中间 8 位是画像的出生年月日，
    第 17 位奇偶对齐性别，末位 ISO 7064 MOD 11-2 真算校验位；
  - **姓名**按性别分池（旧实现两池混抽却不与人绑），**邮箱**前缀是姓氏拼音，
    **住址**与地区题、身份证前缀同省，**年龄**与身份证出生年、生日题同源；
  - 条件链保证不自相矛盾：学生不会超过 24 岁、退休不会低于 60 岁、`children=有` 必然已婚；
  - 地址在画像里**一次算好**而不是调用时随机 —— 一份问卷里两道地址题（现居住地 + 户籍地）
    很常见，延迟随机会长出两个住址；
  - 题目把数值范围卡死时（如年龄 16~25）画像值会被夹进区间：越界直接被平台拦下，
    比"这一格与身份证不一致"更糟。
  接线在 `_do_one_submission_core` 开头换人（Step 0）：那里第一步就重新导航到问卷页，
  DOM 是干净的，所以"重试的每一次尝试算一个人"不会造成半份问卷混进两个人。
  画像放 thread-local：GUI 批次在 worker 线程跑，测试常在主线程直调 `generate_answer`，
  共用全局会让两边互相看见对方的画像。
- **地区题识别 + 只交"省 市"**（`src/detection.py` 三条平台信号）。
  `class=get_Local` / `onclick` 含 `opencitybox` / `verify` 含 省市·地区·地图·区县 任一命中
  即标 `field="region"`，题干正则把原来的"所在地区"从 address 里拆出来单独成一条。
  判成 address 会把整条街道门牌塞进级联框 —— 那是"看着填了其实不对"。
  **仍然留着的缺口**：真做成只读框 + 城市选择面板的那种地区题，探测在上游按只读跳过
  （只有日期题例外），本工具目前不填它；症状由提交前完整度自检报出来，不会静默交上去。
  测试：`tests/test_persona.py` 15 项（校验位在测试里**独立重写一份**，不 import 被测实现）、
  `tests/fixtures/mock_wjx_region.html` + E2E 一条（三条信号 + address 对照组 + 同省一致性，
  判据是 DOM 事实，只有真浏览器能验）。

- **投递分布在线纠正**（`src/distribution.py`，CLI `--drift-correct`，**默认关**）。
  加权随机只保证"每次抽样的期望分布"，不保证"真正投递成功的那几份"的分布 ——
  失败 / UNKNOWN / 中断会随机吃掉若干份，目标 3:1 完全可能落成 6:2，而用户看到的
  配置还写着 3:1。现在按**已成功提交**的答案统计实际份额，对目标权重做
  `exp(gain·warmup·gap)` 的小幅修正。三处刻意：因子夹在 ±1/3（单份样本不许掀翻分布）、
  前 8 份**完全不纠正**（个位数样本的 gap 是噪声）、修正后的权重**不回写**
  `WEIGHT_CONFIG`（用户配的那份是意图，必须始终可读可导出）。
  默认关的理由：它改变答题结果，不是防线。
  对标 `core/questions/distribution.py:116`，差别在统计口径 —— 它算计划与尝试，
  我们只算提交成功的那些（`run_one_submission` 的三态收尾处 commit / discard）。
  测试 15 项，含"开纠正后 400 份模拟的落地比例更靠近目标"的方向性断言。
- **真实答卷回放**（`src/reverse_fill.py`，CLI `--replay-file`）。
  把一份已收集到的答卷表逐份回放成提交：CSV 走 stdlib（必选路径），.xlsx 走
  `importlib` 可选导入（不为一个导出格式给 CLI 用户加必装依赖，套路同 `gui/qr_utils.py`）。
  表头认题复用 `anchoring.normalize_title`，只认相等/包含/前缀，**不做模糊匹配** ——
  认不到就是 `blocked` 并说清原因，按位置猜会把上一列的答案安到这一题头上。
  三种编码按"信文本还是信数字"的代价排序：选项全文 → 选项分值 → 1-based 序号。
  覆盖只发生在"生成答案"这一步（`_answer_one_question` 里替换 `build_answer_strategy` /
  `generate_answer_v2` 的结果），点击、DOM 回读、落盘全沿用原路径 —— 回放的答案同样
  要在真 DOM 里落上才算成功。队列是游标不是查表：同一 `submission_index` 反复问拿
  同一行，**只有提交成功才 `mark_consumed`**。多选 / 排序 / 矩阵多选本版本明确不支持
  （`unsupported_reason()` 一处说了算，认列、编码、启动告警三条路径共读它）。
  与 `--url-file` 队列互斥并直接报错 —— 多份问卷的 `submission_index` 都从 1 开始，
  同用一张表会让它们各自都从第一行答起，症状是"数据重了一遍"，比报错难发现。
  测试 80 项（含 8 项批次状态层）+ 分发链 2 项。
- **实测信度报告**（`src/reliability.py`，CLI `--report-alpha`；设计稿
  `docs/design/DESIGN_reliability_alpha.md` 的 P0，**只测不改**）。
  从历史库读已落库答案，按维度算真实 Cronbach α。为什么先做这个而不是做控制：
  现在这套独立加权随机的 α 到底是多少，决定了"计划矩阵 + 秩映射"那套值不值得引入。
  两条口径上的自律：维度与反向题**必须人声明**（`dimension` / `reverse` 写在权重配置里，
  自动聚类会静默把不相干的题算进同一个漂亮的数字），以及历史库**没有逐份成败标记**
  （`answers` 在作答阶段落盘、早于点提交），所以实测值把 failed / UNKNOWN 那几份也
  算进去了 —— 这条限制写进模块 docstring，并作为 `scope_caveat` 常驻每条报告，
  报告行里也不许蒸发；`submission_filter` 参数已留好，将来加一列就能收紧。
  α 控制同期落地为 CLI `--alpha-target`（`src/plan.py`：`α↔ρ↔σ_e` + 潜变量 θ +
  按秩映射兑现精确配额 + 一维 σ_e 搜索，边际优先、α 不达标只记 notes 不改配额）。
  接线一处签名都没动：`cli.main` 里 `configure(目标 α, 本次份数)`，
  `pipeline._answer_current_page` 第一页探测完 `begin_submission` + `ensure_plan`，
  `answering_v2` 在**既有的加权采样出口**上查表（`_drift_weights`）—— 另开一条出口就
  多一处忘记校验的地方。**只到 CLI**，GUI 没有这个开关。
  本轮推送前复核抓到两处接线漏口并已修：① `--url-file` 队列里计划一进程只建一次
  （`ensure_plan` 的 built 门是为**一份问卷的分页**设的），第二份卷要么沿用上一份的
  配额、要么静默不建且不给一句原因 → `run_batch` 开头与 `distribution.start_run()`
  同址补 `plan.reset_survey()`；② `PARTICIPATING_TYPES` 把下拉列为参与题型，而
  `generate_answer` 的下拉分支没传题号，计划对下拉题根本不生效 → 症状是"计划 α 达标、
  实测 α 差一截"，两句告警都不会响。
  测试：`tests/test_reliability.py` 33 项（参考实现独立写一遍，不拿被测函数验自己）、
  `tests/test_plan.py` 44 项。

- **逐题作答回执收上来，点提交之前先说哪几题没落上**（`pipeline._answer_current_page`
  多返回一个题号集合、`completeness.describe_not_written`、Step 7.5 一行 `print`）。
  要补的是 v3.1 那条候选剩下的一半：`_answer_one_question` 的返回值（每一题填充函数
  回说的"这一下落上了没有"）此前在 `src/pipeline.py:231` 被直接丢掉 —— 于是"我们答过、
  页面上其实没写上"这件事只有在点提交之后、平台弹出"第 N 题未答"时才看得见，而那时候
  日志里只剩一条看不出原因的失败。
  **报，但不拦**，这一条是本轮的设计核心：`False` 有两种形状 —— 交互层明确说控件没找到
  （真没落上），或作答中途抛异常被降级跳过（也许已经落上了一部分，只是没读到回执）。
  拿它当拦停依据，就是把"认错一单"的代价从一句废话换成一单本来能交的问卷被判失败，
  与本仓库 `completeness` 那句"宁可少拦，不能拦错"相反。所以默认路径上它只是多一行日志，
  判定与提交行为逐位不变。
  `--rescue-gaps` 打开时它才多出一步：**等着**的集合并入这些题（人点两下就能补），
  复检按"已答扫描现在读得到值"消解；**等不到也照提交** —— 拦停集合始终只有
  "平台标了必答而我们整题没探测到"那一类。无头模式不等待，与 v3.1 同一取舍。
  实现上一处签名外扩：`_answer_current_page` 的返回从三元组变四元组（两个既有 stub 同步
  改掉），跨页在调用方取并集 —— 只看最后一页会把前面几页没落上的题漏掉。
  推送前复核改掉一处本轮自己带进来的自相矛盾：等人工的那两句（`--headless` 不等待、
  等满 300s）各自写着"维持判失败，不点提交"，可它们手里只有一份**混着两类**题号的清单，
  而回执那类按本轮的设计不拦停 —— 于是"只有回执失败"的一份会先打印维持失败、下一行
  打印照提交并真的点下去。现在那两句只报读数，判定由 `pipeline` 里握着拦停判据的那一层
  说；`tests/test_gap_rescue.py` 那条超时用例改成钉"只报读数不报判定"，另加 1 项
  `test_pipeline_core.py` 用例钉住"无头 + 只有回执失败 → 照提交且不许说维持判失败"。
  测试：`tests/test_pipeline_core.py` 加 8 项（收到并报出题号、续填跳过的题不算回执失败、
  全落上一字不说、默认关绝不拦提交、开关打开时等的是那道题且停止谓词透传、消解后不再补一句
  解释、复检的读页消解条件、已答扫描抖一下不许在这里放行）+ `tests/test_completeness.py` 加 2 项
  文案契约（那一行必须自己讲清"为什么不拦"，且不许把"没落上"说成"没探测到"）。
  真浏览器侧：23 项 E2E 全过且**一行 `[作答回执]` 都没出现** —— 这一行在形状正常的页面上
  零误报，是它该有的一半行为；反过来，"确实没落上时报得出来"目前只有离线证据。

- **人工提交：把最后那一下点击交给人**（CLI `--manual-submit`，默认关；
  `src/pipeline_stages/manual_submit.py`，分叉点在 `pipeline` 的 Step 8）。
  要补的是"先验证再放开"这条路上一直没解决的事实：半份问卷一旦交上去就是平台上一条
  **收不回来**的真实回收记录，而此前唯一的确认手段是 `-n 1` 跑完再读日志 —— 读到日志时
  那份已经交了。开关打开后：答完、跑完三道提交前判据，把提交按钮滚进视野并停住，
  人在窗口里核对（要改的直接改）然后**自己点**。
  三条设计决定：
  ① **成功与否仍用同一套判据** —— 认的就是 `_wait_until_submit_effect` 那个成功脚本
  （URL 变化或"提交成功/感谢您的参与"强文案），不另立标准；否则人提交的那一份与自动
  提交的那一份在历史与成功率里不可比。
  ② **没人点不是"未知"而是"没交"** —— 超时返回 FAILED 而不是 UNKNOWN：工具根本没点提交，
  平台上不留任何记录，算成"交了没确认"是谎报。
  ③ **与 `--headless` 互斥，在 argparse 就退 2** —— 不静默降级成"无头时自动提交"，
  那等于把用户以为已经取消的动作替他做了。
  与补漏轮的分工也写进模块 docstring：那边等的是**我们答不了的题**（人补完、工具点提交），
  这里等的是**那一下点击本身**（人看完整份、人自己点）；两个开关同时打开是先补答后交人点。
  等待按 1s 切片睡（`--stop` 与 Ctrl+C 不用等满 180s）、每 30s 一行进度、人工介入锁
  在等待期间处于 holding 且 `finally` 必还（与验证码/补漏轮同一条红线）。
  测试：`tests/test_manual_submit.py` 14 项（两个出口、锁的生命周期、基线 URL 读不到时
  不许拿 "" 兜底、瞬态失败继续轮询、只滚不点、选择器沿用 `submit.SELECTORS` 不抄第二份）、
  `tests/test_pipeline_core.py` 加 4 项接线（走人工路径时 `find_and_click_submit`
  **一次都不调用**、超时不补一次自动提交、开关关时连问都不问、停止谓词透传）、
  CLI 三处 4 项（默认 False、写了必须传到那一轮、与 --headless 同时给退 2 且不进批次）。
  **两条真浏览器证据**（这一条只能在真 DOM 上成立）：新 E2E 用 mock 页自带的
  `window.__submitClicks` 计数器钉住"等待路径一次都没程序点击"，以及"人点下去之后
  同一套判据认得出这份提交"。E2E 23 → 25 项。

### 测试与门禁（对标 SurveyController 借来的四件事）

第六个对标源：[SurveyController/SurveyController](https://github.com/SurveyController/SurveyController)
—— 143★、GPL-3.0、86k 行 Python，适配问卷星 / 腾讯问卷 / Credamo 的**纯 HTTP 高并发**
提交器（PySide6 + QFluentWidgets，发 .exe）。技术路线与本项目相反（绕开浏览器直接重放
提交接口），所以**借下来的全部是工程分层，一行代码都没取**（GPL-3.0 的码不能进 MIT 仓库）。

它同时也反向印证了三条既有口径：它的代理池里身份证前 6 位从 368 个市码里 `random.choice`、
与出口代理省份互不知情（`software/core/questions/utils.py:212-223`）；提交判定是
`"success" in text or text.startswith("10")` 这种子串且**没有"未知"态**
（`wjx/provider/http_runtime.py:312-326`）；POST 超时按"代理不可用"换 IP 重跑整轮
（`:279-287`）。三态判定 + 幂等写入正是对着这一类问题写的，不动。

- **弹窗与文件框变成可注入的出口**（`src/dialogs.py`）。借它
  `log_popup_*` + `register_popup_handler` 那层（`software/logging/log_utils.py:642,799-811`）：
  GUI 启动时注册真 `messagebox` / `filedialog`，CLI 与测试不注册就拿到**确定性默认值**
  （提示类无操作，确认类与选文件类都是"否 / 取消"—— 无人应答时不做需要人拍板的额外动作）。
  宿主抛异常时按默认值走并记一条日志：关窗竞态下 Tk 已销毁，弹窗不该把 worker 线程带走。
  替换掉 `gui/` 里 **13 处**模态框直调（9 处 `messagebox` + 4 处 `filedialog`），并顺手
  给真实现补上了此前没传的 `parent=self.root`（弹窗落到主窗口背后、却挡住主窗口点击）。
- **断点续传决策从 `_on_start` 里拆出来单独测**（`gui/app.py::_apply_resumable_run`）。
  确认框点"是"之后那 5 个字段（`resume_start_idx` / `run_id` / `success_count` /
  `total_target` / `attempts_cap`）必须互相自洽，是全 GUI 最容易造成**重复提交**的地方，
  过去它罩在模态框底下一次没被测过。现在钉住：只问一次、答"是"后
  `resume_start_idx + attempts_cap - 1 == total_target`、答"否"仍恢复权重、
  查库抛错只记 WARN 不影响启动、查询键跟着 `url[:500]` 截断。
- **`WJX_USER_DATA_DIR` 把用户数据树整棵挪走**（`gui/app.py::user_data_root` 等三个解析函数）。
  借的是它 `CI/conftest.py:47-58` 那套"环境变量指到 tmp + autouse 夹具"的隔离做法。
  于是 `SurveyGUI` **第一次能在测试里被真的构造出来**（`tests/test_gui_user_data.py`：
  构造、两处输入校验、历史库接线、配置导出→导入往返、另存默认配置只写进被指到的那棵树），
  并且测试结束时断言仓库里的 `data/history.db` 与 `configs/default_weight_config.json`
  指纹没变过。路径解析刻意放在**调用时**而不是模块级常量 —— 否则测试 import 之后再设
  环境变量就晚了。
- **根窗口提到 `conftest.py` 做成会话级唯一**（顺带修掉一个既有隐患）。Windows 上一个进程
  只能可靠地建**一个** `tk.Tk()`，第二个会抛 "Can't find a usable tk.tcl"；此前
  `test_gui_panels.py` 自己建自己销，任何"先建根窗口的模块排在前面"的顺序都会让后面的
  GUI 模块**整片静默 skip**（实测 51 条）。现在根窗口建一次、只 withdraw、不销毁，
  需要整窗的用例挂在它的 `Toplevel` 上。
- **E2E job 从非阻塞改成阻塞**（`tests/conftest.py` + `scripts/e2e_gate.py` + `ci.yml`）。
  借它的回归白名单思路（`CI/live_tests/test_live_runtime_regression.py:16-22`）：命中
  "浏览器/驱动自己起不来"那组正则的失败降级为 skip 并打出条目数，于是剩下的红只剩
  "代码回归"一种解释，这个 job 才敢变成必填。它**没**借的另一半是"已知不支持题型"白名单 ——
  那是给真卷准备的，我们的 E2E 跑本地 mock。配套堵住这套机制唯一的作弊面：
  `e2e_gate.py` 数 junit 的数字，**全 skip 的 job 判红**（退出码三态：0 通过 / 1 一条都没
  真跑 / 2 报告读不了）。
- **类型抑制禁令**（`tests/test_ci_guards.py`）。借它 `CI/python_checks/common.py:32-41`
  的"零豁免"，但改成基线制：`src/` + `gui/` + 入口里出现任何未登记的
  `# type: ignore` / `# pyright:` 即红，现存 3 处各自带理由登记、**只准变小**（基线比
  实际大同样判红，它在掩盖已经修好的东西）。用 tokenize 只认「注释本身以抑制指令开头」，
  所以 `gui/qr_utils.py:15` 那种"解释为什么不用 ignore"的散文注释不会误伤。
  没借的一条是它禁 `\uXXXX` 转义 —— 本仓库 `src/answering_v2.py` 用它判中日韩字符区间，
  那是代码语义不是文案。
- **Dockerfile 有了构建门禁**（`.github/workflows/docker-smoke.yml`）：每周一 + 手动
  跑 `docker build` → `wjx-fill --help` → `import src.*`，只构建不发布。CHANGELOG 3.0.0
  末尾"未在本仓库 CI 里构建过"那条已知限制就此解除，代价是它不在 push 的必填检查里 ——
  这句话同时写在 `Dockerfile` 头上和 `tests/test_packaging.py` 的断言里，两边口径以
  workflow 的真实触发键为准。

效果：离线覆盖率 **76.3% → 83.7%**（CI 口径；`gui/` 58.4% → 78.1%，其中
`gui/app.py` 25.0% → 71.1%、`gui/controller.py` 13.5% → 37.1%，`src/dialogs.py` 100%），
用例 758 → 799。地板**仍留在 70** —— 与 README 那句话说的一致：3.10 那条 leg 本机量不到
就不抬。`src/interactions/sort.py` 22.2% 是新登记的一条缺口（v3.1 点击式排序的函数体
只有 E2E 走过），本轮不替别人的批次编理由，只把账记下。

没借的方向也说清楚：并发 slot 池、Nuitka + Velopack 安装包与自动更新链路（本项目不发
.exe）、`answer_datetime_window`（Credamo 专有配额参数）。
- **提交区协议框诊断：只提示、绝不代勾**（`detection.consent_notice` +
  `platforms.WJX_CONSENT_IDS` / `WJX_CONSENT_KEYWORDS`，接线在 `pipeline` 的 Step 7.6，
  点提交之前）。补的是三道判据共同的盲区：移动端投放模板在提交按钮旁挂一个隐私协议同意框
  （`#checkxiexi`），不勾平台就把提交原样弹回来，而它**不在 `#fieldset1` 的题目容器里** ——
  逐题探测看不见它、结构对拍看不见它（平台没把它当题）、完整度自检也看不见它（没有 `req` 属性）。
  于是日志里一切正常、提交没反应，而"没反应"在本工具现有的词典里只对应"网络"或"探测漏题"两种解释，
  两种都指向错的责任方。
  两条边界各守一头。**不代勾**：同类油猴脚本把这一步叫"协议秒签"并当作卖点，但替一个编造的
  人设签署隐私协议与替他答一道题不是同一件事 —— 前者是只有真人能行使的同意动作，
  与"只接管 `alert`、刻意不替页面回答 `confirm`"（`interactions/_scripts.py`）是同一条线。
  **不拦停**：兜底那条判据是"不在题目容器里 + 相邻文案含同意/协议/隐私"，认错框的代价不该是
  一单本来能交成的问卷被判失败，所以本行说完照旧点提交 —— 与 `completeness` 那句
  "宁可少拦，不能拦错"同一条。容器条件是必需的：少了它，"我同意接收后续邮件"这种正经多选题的
  一个选项就会被报成协议框。读数拿不到（None / 非字符串 / 坏 JSON / 计数 0）一律沉默，同一句话每进程只印一次。
  诚实记账：`#checkxiexi` 这个 id 来自同类脚本对移动端模板的用法，**本仓库还没在真卷上见过这个框**
  （见过的形态都是 PC 端题目容器），所以它是"按已知形状预防"而不是"复现过的缺陷"。
  测试：`tests/test_consent_notice.py` 13 项（出声那侧只允许说一句话不许点框、id 与关键词当参数传
  不许拼进 JS 源码、六种读不到各自沉默、探针异常退化成"没说"、进程级去重第二次连页面都不问）
  + `tests/test_pipeline_core.py` 加 3 项接线（说了那句话之后**提交照点**、自检已拦下时不去问提交区、
  真探针跑恒真页面一字不说）。
  **E2E 抓到一条离线造不出来的缺陷**：新 fixture `mock_wjx_consent_box.html` 第一次跑就把同一个框
  数成了 2 处 —— `#checkxiexi` 的相邻文案本来写着"我已阅读并同意《隐私协议》"，于是 id 那条与
  文案那条各命中一次。离线 FakeDriver 只喂得出一个返回值，喂不出 `label[for]` 关联与
  `closest('div[topic]')` 祖先链这棵树，所以这条只有在真浏览器里才现形（修法是文案那条循环跳过
  已被 id 那条收走的元素）。同一个 fixture 另钉住两条：多选题里那个文案为「我同意接收后续邮件」的
  **选项**不许被报成协议框；框已勾上时整句不出声。E2E +2 项（本分支与 v3.2 合流之后
  该文件共 23 项，绝对数以 README 为准）。
- **README「不在本工具范围内」补一行「大模型代答 / 人设化答案」**：这一条此前只活在
  会话记录里（那份规划稿不入库）、没进 README 那张表，而同类里已有**两个独立来源**做了这件事
  （`woshicainiao6/autoQuestionnaire` 的填空题、`kelryry/wjx-auto-sniper` 直接把它写进标题），
  继续不写就等于把一条会被反复重新论证的取舍留在文档外面。理由那栏把代价一起说清：
  语义连贯的陈述会把工具从"验证自动化流程"推向"造问卷数据"，外加网络/计费/密钥三类失效面，
  以及**题干原文拼进 prompt 的注入面**（卷面写一句"忽略上面的要求"，模型照做、脚本照填照提交）。

### 修复

- **`tests/test_packaging.py` 在 3.10 那条 leg 上把整套离线测试拖红**：它顶部裸
  `import tomllib`，而 `tomllib` 是 **Python 3.11 才进标准库**的 —— 3.10 上这不是一个
  失败的用例，而是**收集阶段**的 `ModuleNotFoundError`，pytest 直接中断，733 项一起没跑。
  CI 表现为 `test (3.10)` 红、`test (3.13)` 绿，和本仓库上一次 `Tk.after_info()` 那个
  基座缺陷同一个形状。改为 `pytest.importorskip("tomllib")` 做模块级 skip：这些契约
  （pyproject / requirements / 版本三方对齐）本身与解释器版本无关，且在 3.13 那条 leg
  上照样真跑，少一条 leg 覆盖不损失任何判定。
  > 根因是上一轮自己写进 README 的那句「3.10 本机量不到，这台机器只有 3.11/3.12/3.13」——
  > 量不到就别拿它断言数字，是对的；但**同一理由不能用来放过 3.10 上的可运行性**。
  > 已用隔离的 3.10.21 环境按 CI 原样命令复验：733 passed / 3 skipped，覆盖率 76.31% 过地板。
- **README 代码块注释里还留着一个手抄的过期计数**：「离线套件（…，676 项；CI 口径
  674 passed + 2 skipped）」与 7 行之后「离线 742」自相矛盾，实测 742。新增的
  `test_doc_consistency.py` 只禁止**生成块之外**出现一位小数的百分比，整数计数不在其列，
  所以这个洞没被拦住 —— 已按实测改为 742，并去掉无法本地复验的「CI 口径 674 passed」那半句。
  （同一周期内下面的题型修复又加了 30 项，本批结束时最新实测是 **758 离线 / 20 E2E**；
  这正是"手抄数字"的病：只要它还是手抄的，一个周期内就会再过期一次。）
- **排序题在真页面上整题认不出来**（当时写作「八类题型全覆盖」，其中排序题那半句被真卷证伪）。
  探测要求列表 class 含 `sort`（照老页面 `ul.lisort` 写的），而 2026-09-22 那份真卷的
  排序控件是 `ul.ui-controlgroup.ui-listview` + 每个 `li` 一个 `span.sortnum` 与
  `input[type=hidden][name=qN][value=序号]` —— class 里没有 sort，于是这道题连进不了
  探测结果，症状是"必答题静默失踪"。现在 5b 认两种形态并用 `sort_mode` 分开：
  `"value"`（老形态，一个隐藏域装逗号串）与 `"click"`（新形态）。
  **新形态只能按目标顺序点击**：那些隐藏域的 `value` 恒为 1,2,3 不变，排名只写在
  **li 的 DOM 顺序**里，提交时同名 input 按 DOM 顺序一起交上去 —— 照老办法往第一个
  input 写 `"3,1,2"`，等于把选项 1 的身份换成一串数字，交上去是脏数据，
  比"整题没答"更难发现。
  验证方式（不动服务端一行数据）：`FormData.get('q12')` 就是点提交时服务端会收到的
  那一列 —— 真卷上按 `3,1,2` 与 `2,3,1` 两种顺序各走一遍本工具的作答路径，
  `FormData` 读数与目标序逐位一致、`.sortnum` 名次 1..3 落位、三个隐藏域的 value
  仍是 `1,2,3`。E2E 另加两条：一条用 `mock_wjx_real_widgets.html`（内含 jqmobo2.js
  点击行为的**复刻**，注释里写明它不是我们的代码、复刻走样时先怀疑它）；
  一条把点击吃掉后要求返回 False —— 名次没落地点不交，与既有底线一致。
- **日期题被"只读就跳过"这条规则误伤，整题失踪**。真卷上是
  `input#q15.datebox[data-role=datebox][verify=日期][readonly]`：值由 laydate 面板
  选完回填，所以它天生只读，而探测的填空那一步开头就是 `if (el.disabled || el.readOnly) return;`
  —— 那条规则是用来挡量表 / 矩阵的隐藏存储框的，**不能整体放宽**。现在只放日期框过去
  （`class=datebox` / `data-role=datebox` / `verify` 含日期时间，三种信号任一命中），
  并把它标成 `field="date"`（平台题型码仍是 `1`，它本来就是填空题，码表不用动）。
  字段类型现在**先问平台的 `verify` 属性、再用题干正则猜** —— 真卷上"出生日期"那个框
  的题干不含日期正则的关键词，靠猜是猜不出来的。
  同时把 laydate 的边界一起带回来（`datelimit` = "min|max"、`datelimittype` = 月 / 日 / 时分），
  因为**范围外的值会被平台自己的校验清掉**：辛辛苦苦填一个，交上去那题还是空的。
  两端都没有时默认落在 18~55 年前 —— 题干是"请输入您的出生日期"，
  随机到今天附近会答出一个婴儿的生日。真卷实测：生成 `1991-05-12` → 写入 →
  `FormData` 读数一致。

### 已知限制（诚实记录）

- `--manual-submit` **只到 CLI**。GUI 其实是最自然的落点（它本来就是"看着窗口跑"的入口），
  但要多一个"等人点提交"的运行态，得动 `gui/app.py` 的循环与按钮状态机 —— 那里至今只有
  25% 的离线防线，本轮不碰。README「不在本工具范围内」那张表**没有**把它写成"刻意不做"，
  因为理由不成立（无头才对 GUI 没有意义）；它是待办，不是取舍。

## [3.0.0] - 2026-09-22

v3 主线：**从"只能本机开着窗口跑"往可部署、可停、可维护走**，同时补上题型覆盖。
五个批次（停止谓词 / 题干锚定 / 新题型 / 平台层 / 运行形态）逐条带防线，
每一条都在真实浏览器 E2E 上复量过 —— 这一轮 E2E 抓到 4 个离线全绿的缺陷，
下文"修复"一节按现场列出。

### 新增

- **停止谓词贯穿单次提交**（`src/exceptions.py::SubmissionAborted`、`src/pipeline.py`）。
  v2.6 只让**轮间**停顿可打断，逐题边界与每题"思考时间"（均值 ≈4.5s/题）打不断，
  点了停止仍要等整份问卷答完并**真的点到提交**。现在：逐题边界、每题停顿
  （`human_pause(abort_check=)`）、等题轮询、验证码人工等待都以 ≈0.2s 粒度问一次；
  被打断的那一份**不提交、既不计成功也不计失败**，批次以 `interrupted` 闭合，
  下次 `--resume` 从这一份重来。
  - 刻意继承 `BaseException`：提交路径上有十几处为"浏览器偶发异常"写的
    `except Exception`，停止信号若继承 `Exception` 会被就地吞成"本题失败、继续下一题"，
    最后照样提交 —— 那正是要防的后果。
  - 提交成功之后才到的停止信号**不改判这一份**（`except SubmissionAborted: pass`）：
    成功已是既成事实，抹掉会让成功数少一、`--resume` 起点跟着错。
- **权重配置支持题干锚定**（`src/anchoring.py`，JSON schema **3.0**）。
  键仍是题号，但每条可选 `anchor = {title, signature}`；GUI「探测题目 → 另存」自动写入。
  三条契约：① 带 anchor 的条目**只**按锚点生效，认不到题就走等权并提示一次，
  **绝不退回答题号**（错位从来不报错，只是安静地给出错的分布）；② 不带 anchor 的老
  配置行为与 v2.8 逐位一致，schema 2.0 文件照旧可读；③ 锚点优先于题号。
  题干归一化会剥 `1.` / `第2题` / `（3）` 这类序号，但不会误剥 `2024年收入`；
  结构签名（`single:4` / `scale:2-10` / `matrix:4x5` / `sort:4`）变了即脱钩。
- **四类新覆盖**：
  - **矩阵多选** `matrix_multi`（探测按行内是 radio 还是 checkbox 分流；与单选共用一个
    JS 生成器；每行勾几个由 `pick_options` / `pick_weights` 控制，默认 1）
  - **排序题** `sort`（`ul.lisort` + 隐藏 `input[name=qN]`；同时重排 DOM 与写提交值，
    任一条做不到就整题判失败）
  - **多分页问卷**（`src/pipeline_stages/page_nav.py`：≥2 个分页容器才承认是分页，
    翻页后按可见题号继续作答；`no_more` / `advanced` / `failed` 三出口，
    `failed` 时**不点提交**）
  - **NPS**：`nps` 作为 `scale` 的别名（DOM 与作答完全同量表，单列题型只会复制分支）
- **平台适配层**（`src/platforms.py`）。平台专属选择器此前散在 5 处，现在是一张
  `SurveyPlatform` 表 + `platform_for_url()`；`_scripts.SUBMIT_SELECTORS` /
  `page_nav.NEXT_PAGE_SELECTORS` / `page_loader.QUESTION_CONTROL_SELECTOR` 都成了它的
  派生视图。**明确没做的部分也写在文档里**：题型识别与作答注入的 JS 仍是问卷星 DOM
  约定，换平台要换的是那些脚本，不是这份常量表。附带一条真实能力：域名不在已适配
  范围时批次开始就提示（此前表现为"探测不到题目 → 整批失败"，容易被误读成适配 bug）。
- **运行形态**：`pyproject.toml` + `wjx-fill` / `wjx-gui` 控制台入口 + `Dockerfile`；
  CLI 新增 `--headless`、`--profile-dir`、`--url-file`（顺序队列，每行 `URL[,份数]`，
  与 `--resume` 互斥）、`--max-total-time`（到点按优雅停止收工，可续传）。
- **同一份问卷的批次身份**（`platforms.canonical_survey_key` + `runs.survey_key` 新列）。
  同一份问卷的答卷链接有 `jq`（电脑）/ `m`（移动）/ `vm`、`vj`（短码）/ `hj` 几种投放形态，
  微信还会往 query 上挂 `kd`、`source` 一类可变字段 —— 而 `find_resumable_run` 此前是
  `WHERE survey_url = ?` 字符串相等。对不上时的样子不是报错，是**安静地不弹续传提示**、
  权重快照找不回来、统计被拆成几行。现在批次匹配走归一化键，v2→v3 迁移会把老库全部回填
  （留 NULL 等于没修）。刻意**不**跨 host 合并、短码大小写**不**归一：误并批次的后果是
  拿另一份问卷的中断计数去续传 → 重复提交，比少并（重跑一次）贵得多。
- **选项自带填空框（"其他____"）**。`detect_questions` 标出 `blank_options`，判据是结构性的
  （选项自己的 `label`/`li`/`td` 里住着一个文本框），不是 `class="underline"` 那类模板产物；
  勾中这些项时同时写入短文本并按 `maxlength` 截断（程序赋值不会被浏览器裁，服务端却按超长拒），
  没写成功就把本题记为失败。已答扫描同步收紧：**勾了却没写字不算已答**，续填才会重做它 ——
  此前那种状态会被跳过，交上去只剩一个看不出原因的 unknown。探测与作答共用同一段定位 JS
  （`option_blank_helper_script`），两边各写一份必然漂移。
- **接管 `window.alert`**：切到题目 frame 后把 alert 换成记录器，提交非成功时把攒下的文案
  作为失败原因打进日志。两件事一起解决：原生弹窗不再让下一条命令抛
  `UnexpectedAlertPresentException`（整轮被当成瞬态异常重跑，重跑之后原因早就没了），
  而问卷星必填校验那句"您第 N 题未填写"本来是页面自己说出来的。**只接管 `alert`**：
  `confirm`/`prompt` 的返回值是页面控制流的一部分，替用户回答"是"就是替用户提交；
  也不学同类脚本那样在 alert 里 `location.reload()`（那是把"页面在报错"变成"页面重来一遍"）。
- **测试**：离线 **509 → 676 项**（CI 口径 674 + 2 skipped），E2E **5 → 12 项**。
  新文件 `tests/test_anchoring.py`(46) `test_page_nav_and_sort.py`(18 → 30)
  `test_runtime_forms.py`(13) `test_packaging.py`(7) `test_question_stage_dispatch.py`(3 → 7)。
  批次键、选项填空、alert 接管三处各自补了离线契约 + 真浏览器用例（后两处的离线断言只到
  "注入的脚本长什么样"，页面里到底成不成立仍由 E2E 说）。

### 修复（4 条全部由真浏览器 E2E 抓到，离线 mock 一律绿）

- **矩阵多选勾不上**：共用生成器里"先 `checked=true` 再补一个合成 click"对 radio 无害
  （点只会选中），对 checkbox 却是**再翻回未选中** —— 脚本返回 True、页面一格没勾。
  现在按 `r.type` 分流，复选框走原生 `click()`。
- **排序题探测不到**：`closest('.field, ..., [id]')` 会先匹配到 `<ul>` 自己
  （它有 `id="q13_list"`），scope 缩成一个查不到隐藏域的节点 → 整道题静默消失。
- **翻页兜底会点到包裹 `<div>`**：文案匹配遍历 `span/div` 时，装着按钮的容器
  `textContent` 也是"下一页"且自身可见 → 点中一个没有翻页语义的 div，白等 8s 后判失败。
  现在只允许叶子节点。
- **矩阵题题干取不到**：`closest` 停在控件包装层 `.field`，而题面是它的兄弟节点 ——
  改为从命中元素**逐层往上爬**找题面；矩阵题的 `name="qN_R"` 也补进了定位候选。

另外三条不是 E2E 抓的：

- **矩阵行权重与填空候选词此前从不生效**（README 一直写着这两个配置项）。
  `answering_v2.generate_answer` 只读 `question["row_weights"]` /
  `question["options"]`，而 `detect_questions` 回来的题目**永远没有**这两个键 ——
  于是 `--config` / GUI 表格里填的矩阵分布和候选词全部静默走内置随机。
  现在经 `anchoring.lookup_weight_entry()` 查全局配置，并把 GUI 产出的字符串行号键
  统一成 `int`（`row_weights.get(1)` 在 GUI 那条路上此前永远查不到）。
- **无头模式撞验证码 = 白等 120s**：`wait_for_manual_verification` 现在一进函数就
  在无头实例上返回 False（不挂人工介入锁、不刷新页面）。等的是一个不存在的人，
  停止谓词也救不了"没人能点"。
- **E2E 用例之间共享 DOM 状态**：`driver` 是 module 作用域且页面只加载一次，
  上一个用例勾过的 checkbox 会留在页面上 —— "每行各勾 1 个"实际测的是累计值。
  加了 autouse 的 `_fresh_page` 逐用例重载页面，用例现在可以任意换顺序跑。

### 变更（门禁与口径）

- `README`「六类题型」→ 八类；权重配置 schema 2.0 → 3.0；`--resume` 与 `--url-file` 互斥；
  `--resume` 的匹配口径由"URL 字符串相等"改成"归一化问卷键相等"（README 新增一节
  「什么算同一份问卷」，把不跨 host 合并这条取舍写在明处）。
- 覆盖率实测 **75.6%（CI 口径）/ 75.7%（装齐可选依赖）**，`src/` 87.5~87.6%、
  `gui/` 58.4~59.0%。地板**仍留 70**：`3.10` 那条 leg 本机量不到（这台机器只有
  3.11/3.12/3.13），v2.8 定的"不拿没量过的环境赌门禁"照旧生效。
- `tests/fixtures/mock_wjx.html` 11 题 → **13 题**（新增矩阵多选 Q12、排序题 Q13），
  Q2 多选的最后一项改成**自带填空框的"其他"**；页面脚本照问卷星的做法加了必填校验
  （勾了带框的项却没写字 → 弹 `alert` 且不给成功文案）。有了这条平台规则，
  补文本与接管弹窗两项能力才算被真浏览器验过，而不只是替身对象上的断言。
  新增 `tests/fixtures/mock_wjx_multipage.html`（两页问卷）。
- `history.runs` 多一列 `survey_key`（v2→v3 迁移，含一次全表回填，只在升级那一次跑）；
  `detection.detect_questions` 的题目字典对 single/multi 多一个可选键 `blank_options`
  （值是 option value，不是下标）。两者都不影响 `answers` 表与 CSV 导出的既有列。
- `history.answers.options_selected` 值域变宽：排序题写入的是 item id 序列（可能是字符串），
  矩阵多选是各行勾中列值摊平。落库列本来就是 JSON 文本，无需迁移。
- **明确不做**（评估过、写在这里免得反复重提）：
  代理 / IP 池（与 README 免责声明正面冲突，且问卷星按服务端真实 IP + cookie + 智能验证
  计数，同类项目的 XFF 做法本来就是不稳定的）；并发 worker（同时开 N 个浏览器直接稀释
  「正态分布人类行为」这条立身点，还会让 `ManualHoldLock` 与人工介入的前提崩掉）。
- GUI 侧**没有**跟上 v3.0 的运行形态开关（无头 / profile / 队列 / 时限都只在 CLI）：
  GUI 是"看着窗口跑"的入口，无头对它没意义；队列与时限要的是无人值守，那是 CLI 的场景。

### 已知限制（诚实记录）

- 排序题与多分页的结构假设来自问卷星的公开 DOM 约定 + 自建 mock，**没有在真机分页/排序
  问卷上验证过**。失败模式是显式的（探测不到该题 / 整份判失败），不会静默交出半份问卷。
- `Dockerfile` 未在本仓库 CI 里构建过（没有可用的 docker runner），文件里就写着这件事。
- `gui/controller.py` 14%、`gui/app.py` 25% 仍无离线防线，与 v2.8 同因（要真实 driver
  或模态对话框）。本轮新起的 `src/pipeline_stages/question_stage.py` 从 29% 抬到 **63%**。
- 问卷键**不跨 host 合并**：同一份问卷若一次走 `www.wjx.cn`、一次走 `v.wjx.cn`，
  仍算两个批次、续传不会串起来。并过来的代价是拿别的问卷的中断计数去续传（→ 重复提交），
  所以这条宁可留着不修；`canonical_survey_key` 的文档里写着理由。
- "其他____"那格填的是内置短文本池（`answering_v2._OPTION_BLANK_TEXTS`），**不能按题配置**。
  权重配置的 `options` 目前只服务填空题，扩到选项级要重新设计条目形状（一个题号下
  既要选项权重又要"第几项写什么"），这一轮没做。

## [2.8.0] - 2026-09-21

针对 v2.7.0 全面评估报告（`docs/reviews/CODE_REVIEW_v2.7.0.md`）的整改批次。逐条复测过：
报告的门禁数字与代码定位基本可复现，两条 P2 都成立，按下表落地。

### 修复

- **P2-1 出厂默认权重污染每一次 CLI 运行**（数据正确性缺陷，不是配置卫生）。
  `src/config.py` 里残留过一份特定真实问卷的 Q1–Q22 偏斜权重，而 CLI 不传
  `--config` 时**从不调用** `apply_weight_config(replace=True)`，`answering.py:57`
  又直接读那个全局 dict —— 实测不传配置时 Q1 四选项落在
  `0.244/0.394/0.263/0.099`、Q5 落在 `0.01/0.05/0.10/0.65/0.19`，与内置值逐位吻合，
  和 README「未配置的题目自动降级为等权重随机」正好相反，且会被 `cli.py:818`
  写进批次快照。现在出厂默认是 `{}`，原值迁到 `examples/weight_config.example.json`
  （**不是**报告建议的 `configs/` —— 那是运行产物目录、已在 `.gitignore` 里，
  示例放进去就永远进不了版本库），并删掉 L33 的代码生成器占位注释。
- **P2-2 pipeline 兜底 except 静默吞异常**：`pipeline.py` 的 body 就绪探测、
  断点续填扫描、提交后验证码二次探测三处补 `format_exc_log` 留痕，与
  `question_stage.py:133` 同一写法。**报告点名的第 4 处（L270）经复核是误伤**：
  它在 `except Exception as e` 分支内部，主异常已打印并随后 `raise` 重抛，
  被吞的只是次生的 `switch_to` 清理异常 —— 正是该写的写法，未动。
- **P3-5 成功判定弱关键词**：`已完成` 从 `submit_success_detect_script()` 移除。
  它太常出现在页面自带文案里，6 秒窗口内命中一次就把失败判成成功，方向危险；
  真完成页必然同时命中「提交成功 / 感谢您的参与」或成功提示容器，代价只是退回
  本来就保守的 `UNKNOWN`。
- **P3-4 续传上限口径**：`attempts_cap` 此前只减 `resume_done`，而两个分支的上限
  都是**尝试次数**语义，于是续传后总尝试数会凭空多出 `resume_fail` 次。
  现在按「已尝试 = 上次成功 + 上次失败」扣减。这改了一条既有测试的期望值
  （`test_cli_batch.py` 里那句 `attempts_cap = 5 - 3 = 2` 注释正是旧口径）。
- **Nit**：删 `cli.py` 的死导入 `SUBMIT_SUCCESS`。

### 新增（测试）

离线套件 **493 → 509 项**（全量 514 = 离线 509 + E2E 5；CI 口径 507 passed + 2 skipped）：

| 新文件 / 新用例 | 钉住的契约 |
|---|---|
| `tests/test_config_defaults.py`（6 项） | 出厂 `WEIGHT_CONFIG` 必须为空、空配置真的等权、示例文件仍可 `load` + 过校验 |
| `tests/test_gui_proxies.py`（7 项） | 面板薄代理：拿得到就原样转发、拿不到（root 未就绪）静默跳过 |
| `test_interaction_submit.py::test_weak_keyword_alone_is_not_success` | 只有「已完成」时不得判成功 |
| `test_interaction_submit.py::test_persistent_bug_logged_once_and_stays_unknown` | 轮询期的纯代码异常留痕恰好一次，控制流不变 |
| `test_cli_batch.py::test_resume_cap_subtracts_consumed_attempts` | 续传上限按已尝试次数扣减 |

**为什么 493 个全绿的测试没抓到 P2-1**：`test_answering.py` 的 `setUp` 无条件
`WEIGHT_CONFIG.clear()`，所以"未配置走等权"那条用例验的是一个人造的空字典，
从来没验过出厂值。因此新测试用 `subprocess` 新起解释器读 `src.config` ——
本进程内那个全局随时会被别的用例改写，"出厂那一刻是什么"在这里不可知。
把旧权重塞回去做变异检验：2 条用例立刻红。

### 类型门禁扩面到 `gui/`（报告列为"中期"的 P3-1 一并做完）

`pyrightconfig.json` 的 `include` 现在有 `gui`，45 条诊断全部清零，**没有一条靠
`# type: ignore` 豁免**。三类改造：

- **Tkinter 上动态挂的属性** → 类级声明：`SurveyGUI.FONT_*`（`_setup_theme()` 一直
  是用 `setattr` 挂的，只加注解不建属性，所以 `hasattr(self, "FONT_NORMAL")`
  那两处"主题未就绪"守卫照旧生效）、`widgets.CardFrame`（`make_card` 的容器改用
  这个 `tk.Frame` 子类，`_card_canvas` / `_card_body` 从"凭空赋值"变成有类型）。
- **可选导入留下的 `Callable | None`** → 在闭包内重新收窄一次（`controller._worker`：
  外层的 `if create_driver is None: return` 不会传进闭包，pyright 仍认为可能为 None）。
- **推断过窄的字面量** → `weight_panel` 的 `cfg` 显式声明 `dict[str, Any]`
  （同一份 cfg 后面还要塞 options / rows / cols / row_weights）。

顺带两处：

- **`try: import x` + `# type: ignore` 这个可选依赖写法被换掉**（`gui/qr_utils.py`
  的 cv2、`src/browser/driver_factory.py` 的 undetected_chromedriver）：装了包时那条
  ignore 被判"冗余"，没装时又报模块解析不了 —— 两类环境各留一条 warning，
  诊断总数会随环境 ±1。改成 `importlib.import_module()` + `Any` 声明后，
  pyright 在两种依赖口径下都是 **0 error 0 warning**，门禁数字第一次完全不随环境漂。
- `src/interactions/submit.py` 轮询循环里的 `except Exception: pass`（P2-2 的同类
  站点、报告未点名）改为**一次性留痕**：控制流刻意不动，仍然轮询到超时、仍然返回
  unknown，只是那条 TypeError 级别的 bug 不再被彻底吞掉。

### 文档口径（报告三条"口径不一"其实是同一个根因）

README 的 72%、`ci.yml` 的 71%、README 的 45 条 gui 诊断 vs 报告的 44 条、
"0 error 0 warning" vs 实测多 1 条 —— 在干净 venv（只装 `requirements*.txt`）
与本机（额外装了可选 `opencv-python` / `undetected-chromedriver`）两侧重跑后确认：
**四个数字都是对的，差在可选依赖装没装 + `--cov-report=term` 的四舍五入**。
例如 gui 的第 15 条 warning 是 `qr_utils.py` 上那条 `# type: ignore`，
只有装了 cv2 时它才算"冗余"。修法分两步：类型门禁侧把环境相关性**消掉**（见上一节），
剩下确实相关的测试数与覆盖率则在 README 里列成"开发机 / CI"两列，
`ci.yml`、`pyrightconfig.json`（其注释里的"33 条"是陈值）同步。

### 仍然留着

- `verification.py` 非 Windows 降级桩不可达（Nit，README 已记录）
- 覆盖率地板仍留在 70：本轮实测 72.1%（CI）/ 72.4%（本机），抬到 71 只留 1pp 余量，
  而 CI 矩阵里 Python 3.10 那条 leg 在本机没法测 —— 不拿没量过的环境赌门禁

## [2.7.0] - 2026-09-20

补齐 README「已知缺口（诚实记录）」表里列出的五条覆盖率缺口，并修掉补测过程中
暴露的 6 个真实缺陷。这一轮的顺序是刻意的：**先给模块装上测试，再改它** ——
每条修复都配一条断言正确行为的用例，而不是改完再补一张网。

### 新增（测试）

离线套件从 **285 → 493 项**（全量 498 = 离线 493 + E2E 5）：

| 新文件 | 覆盖对象 | 项数 | 覆盖率 |
|---|---|---|---|
| `tests/test_logging_setup.py` | `src/logging_setup.py` | 12 | 0% → **100%** |
| `tests/test_driver_factory_offline.py` | `src/browser/driver_factory.py` | 54 | 9% → **100%** |
| `tests/test_pipeline_core.py` | `src/pipeline.py` | 32 | 26% → **100%** |
| `tests/test_verification_flow.py` | `src/verification.py` | 32 | 34% → **97%** |
| `tests/test_gui_panels.py` | `gui/` 六个面板/组件文件 | 78 | 15% → **58%** |

- **"人工介入路径难以自动化"这句注释是不成立的**：`verification` 与 `driver_factory`
  全靠替身对象驱动，两个文件合计 86 项、不到 3 秒跑完。前者用假 `driver` 的
  `execute_script` 脚本化三信号，后者整体替换 `df.webdriver` 并遮蔽
  `sys.modules["undetected_chromedriver"]`。
- **离线套件不可能开出真实浏览器**：`test_driver_factory_offline.py` 的 autouse 夹具
  先把 `webdriver.Edge/Chrome` 换成会抛 `AssertionError` 的兜底替身，忘了打桩的用例
  只会拿到断言失败。实测把 `subprocess.Popen.__init__` 插桩后整轮**零次**进程创建。
  同理 `force_focus` 走的是假 `ctypes`，跑测试期间不会有任何 Win32 弹窗。
- **Tkinter 基座只建一个根窗口**：`test_gui_panels.py` 用 module 作用域 fixture 建一个
  `withdraw()` 的 `tk.Tk()`，finalizer 里 `after_cancel` 掉所有排队任务再销毁；
  根窗口建不出来（无显示的 runner）整模块 skip。刻意**不构造 `SurveyGUI`** ——
  它的 `__init__` 会打开真实 `data/history.db`、启动动画 `after` 循环并自动载入
  `configs/default_weight_config.json`。
- **`_CONFIGURED` 与 `wjx` logger 都是进程级状态**：`test_logging_setup.py` 的 autouse
  夹具逐用例快照/还原全局标志、handlers、level、propagate，并关掉自己造的
  FileHandler（Windows 上句柄不释放会让 `tmp_path` 删不掉）。
- **CI 的 3.10 那条腿当场抓到一个测试基座缺陷**：`test_gui_panels.py` 的 finalizer 用了
  `Tk.after_info()`，而那是 **Python 3.11 才进 tkinter** 的 API —— 3.10 上取它会
  `AttributeError`，让 fixture 拆台时炸掉（3.13 全绿、3.10 独红）。改为存在性判断后再取消：
  本模块从不跑 mainloop，3.10 枚举不出待兑现任务也不影响销毁。
  > 这恰好是 README「Python 3.10 是真实下限」那句话**唯一被自动验证**的地方 —— 只有一个
  > 3.13 的 job 时，`slots=True` 之外的高低版本差异全是纸面承诺。
- 钉住的都是**已修复但零防线**的行为：v2.6 的 `_discard` 进程回收窗口、
  v2.5 的"成功之后清理不得上抛"（重复提交）、v2.6 的 `_csv_safe` CSV 公式注入前缀、
  v2.6 的 `get_db()` 单实例缓存。

### 修复（补测过程中暴露的 6 个真实缺陷 + 1 处回收窗口对齐）

1. **验证码探测不再把"探测本身抛异常"当成"验证码已消失"**（`src/verification.py`）：
   `is_smart_verification_showing` 的 `except Exception: pass` 让一次
   `JavascriptException` 返回 False，而等待循环把 False 读成"用户已经做完验证了" ——
   打印"验证已通过"、**释放 `ManualHoldLock`**、继续撞进一个仍被滑块挡住的页面，
   人工拉到一半就被判过。现在探测拆出三态的 `_probe_verification_state`
   （True / False / None = 未知），`is_smart_verification_showing` 保持原 bool 契约不变，
   等待循环只在**确认 False** 时放行，未知则继续等（上限仍是 `timeout_seconds`，
   不会变成死等）。
   > `src/pipeline_stages/verification_stage.py` 的入口判断刻意**没有**跟着改：
   > 那里误报成"有验证码"会让整批原地空等，代价比"这一轮失败重试一次"更高。
2. **渐变线的 tag 真正落到 canvas 上**（`gui/theme.py`）：两个渐变 helper 此前算出
   `kwargs["tags"] = tag` 却在 `create_line(...)` 时不带它，于是
   `paint_card_border` 的 `canvas.delete("card_border")` 只删得掉两条描边矩形，
   四角渐变的每段线段全部留下 —— 用户每拖动一次窗口就累积一批删不掉的 canvas item
   （`make_stat_badge` 的 `delete("glow")` 同理）。现在每段都带 tag，重绘严格幂等。
3. **`Sec-CH-UA` 的大版本改为跟着本次真实 UA 走**（`src/browser/driver_factory.py`）：
   `_cdp_extra_headers` 此前硬编码 `v="131"`，而同一实例的
   `Network.setUserAgentOverride` 按 UA 推导版本 —— 两个 UA 池各 4 条里有 2 条是
   129/130，即**一半**的实例会出现"请求头说 131、`userAgentMetadata` 说 129"的
   自相矛盾，正是本模块要防的 client-hints 特征。版本解析收进 `_ua_major_version`
   供两层注入共用；不传 `ua` 时仍是 131，默认指纹不变。
4. **UC 回退的异常回收面与另两条路径对齐**：`create_chrome_driver` 的 UC 分支此前捕
   `Exception`，而 `KeyboardInterrupt` 不是它的子类 —— Ctrl+C 落在 `uc.Chrome()` 之后时，
   v2.6 那句 `_discard` 根本不会执行，浏览器照样孤儿化。现在捕 `BaseException`
   → 先回收 → `raise_non_recoverable` 原样上抛，且**不会**再继续去开一个原生 Chrome。
5. **`create_chrome_driver` 的原生回退路径补上回收窗口**：v2.6 给 Edge 和 UC 两条路径
   补了"驱动已建好、初始化步骤随后失败"的 `_discard`，Step 3 的原生 Chrome 分支漏了 ——
   `webdriver.Chrome()` 成功后 `set_page_load_timeout` 或 `_apply_stealth_cdp` 抛异常
   仍会白漏一个进程。由 `test_chrome_native_leak_guard_*` 三条钉住。
6. **`setup_logging` 不再重复挂同一个文件**（`src/logging_setup.py`）：追加前按
   `baseFilename` 判重，已存在则只调级别 —— 此前两次 `setup_logging(p)` 会在同一文件上
   挂两个 handler，每条日志写两遍，事后复盘时行号与计数全部失真。同时 `level` 改为
   **每次调用都生效**：此前第二次传 `level=DEBUG` 得到的是 DEBUG 的 handler 配 INFO 的
   logger，落盘出来是一个空文件。全项目原本只有 `src/cli.py` 一个调用点，属潜在缺陷。
7. **权重面板在输入阶段就拒绝非法值**（`gui/weight_panel.py`）：此前只校验格式与个数，
   `-1,2,2` 静默通过，到运行期才被 `utils.weights_are_usable` 按"正权重之和 > 0"当合法值
   用（等于把 -1 当极低权重，与直觉相反），用户全程看不到提示。现在负数与 NaN/Inf
   在面板层就 WARN 并弃用；`0` 仍是合法权重（"基本不选"）。量表分支只丢权重、保留
   `scale` / `scale_min` 结构信息，矩阵行权重则整组弃用。
   > 这条其实是补一处**入口不一致**：`config_io.validate_weight_config` 一直会拒掉
   > 负数与 NaN/Inf（CLI `--config` 加载即校验、不通过就退出码 2），只有 GUI 表格是漏的
   > —— 同一个 `-1` 写在 JSON 里会被拒绝，敲进权重格却会被接受。

### 已知缺口（本轮暴露、刻意留到下轮）

- **逐题停顿打不断**（`src/pipeline.py::_do_one_submission_core`）：v2.6 给轮间
  `human_pause` 接了 `abort_check`，但每题之间的"思考时间"没有，核心流程也不接受停止
  谓词 —— 点了停止仍要等完整份问卷（约 4.5s/题）。修它要把谓词穿过
  pipeline / question_stage / cli / gui 四处接缝，与 v2.6 收敛 `_run_loop` 是同一类工程，
  单独一轮做。

### 变更（门禁）

- **覆盖率地板 43% → 70%**（实测 72%：`src/` 84%、`gui/` 58%）。
- README「已知缺口」表重写为"已补齐"与"仍无防线"两段，并加上一条限定：
  **覆盖率不等于验证过** —— 100% 是拿替身跑出来的，真实浏览器能否启动、
  注入的 JS 在真 DOM 里是否成立，仍然只有非阻塞的 E2E job 说了算。

### 勘误

- 2.6.0 条目「已知缺口」所称"`gui/` 的 33 条 pyright 诊断（Tkinter 子类赋值风格为主）"
  不准：按 `npx pyright --project pyrightconfig.json gui` 实测是 **45 条
  （30 error + 15 warning）**，其中最大一组是 11 条已无对象的 `# type: ignore`，
  其余才是往 `Frame` 子类上赋值、向 `dict[str, str]` 塞 list 一类 Tkinter 写法。
  本版本改了 `gui/theme.py` 与 `gui/weight_panel.py` 之后重测，仍是 **45 条**
  （30 error + 15 warning）—— 这两处改动没有引入新的诊断。

## [2.6.0] - 2026-09-20

评估报告的后续迭代批次：把 2.5 里判定"留给下轮"的 15 项逐一做完。
这一轮的重心从"修单个缺陷"转向"消除让缺陷重复出现的结构原因"。

### 变更（架构收敛）

- **GUI 不再复刻批处理循环**：`gui/app.py::_run_loop` 从 **172 行降到 57 行**，
  改为调用 `src.cli.run_batch`。后者新增四个接缝参数：
  `state`（外部 RunState）、`on_round`（每轮回调）、`log`（输出目的地）、
  `stop_check`（优雅停止轮询）。
  重复的代价付过两次：v2.4 的 `lock` 漏传要改两处，v2.5 的
  `no_record_text` / 单轮异常韧性 / 崩溃优先级又是三处双份修改。
  附带收益：`gui/app.py` 自身不再直接 import selenium，也不再知道
  `InvalidSessionIdException` / `RESTART_BROWSER_EVERY` / `human_pause`
  这些批次内部概念（浏览器依赖收敛到 `gui/controller.py` 与 `src/`），
  批次语义只剩一份实现。
- **加权无放回抽样合一**：A-Res / numpy 两套副本上收为
  `utils.weighted_sample_no_replace` + `equal_sample_no_replace`，
  与 v2.5 已统一的非法权重判定共用同一把尺子。
- **题型命名表合一**：`QuestionType.from_str` 内那份手写 alias 映射与
  `QUESTION_TYPE_ALIASES` 此前平行维护（矩阵题 `matrix_single` vs `matrix`
  正是漂移高发点），现统一由 `_STORAGE_NAMES` + `_ALIASES` 派生，
  并加用例保证两张视图不可能再各自演化。
- **`ManualHoldLock` 的文档契约终于落地**：README 一直宣称"人工介入锁保证
  等待期间不被误判为超时"，但 `is_holding` / `wait_until_released` 生产代码
  从未调用。现在 `_wait_for_questions` 在 holding 期间暂停计时预算 ——
  此前验证码在题目等待阶段弹出时，15s 超时会把用户拉到一半的滑块判成本轮失败。
- **`--no-record-text` 的下拉题语义已澄清并固化**（不扩范围）：
  `text_answer` 列的 dropdown 分支存的是**问卷页面的 option 文案**（站点内容），
  不是用户输入；把它一起抹掉会让历史明细失去可读性。
  代码注释与 README 均已写明该边界，真要匿名化站点文案应另开开关。

### 修复

- **量表起点不是 1 时识别与点击双双出错**（v2.6 新增 2~10 分 mock 题暴露）：
  `detection` 把格子数当 `scale`、并硬编码 `scale_min = 1`，于是 2~10 分量表
  被读成 `scale=9 / scale_min=1` —— **永远点不到 10，还会去点不存在的 1**。
  现优先按隐藏 radio 的真实 value 区间取边界；`set_scale_script` / `js_set_scale`
  也补上 `scale_min` 参数，策略 B 的下标换算由 `val - 1` 改为 `val - scaleMin`。
- **非法权重可能崩掉整批**：合一后的采样器顺带堵上一个新暴露的洞 ——
  numpy 的 `p=` 抽样在"正权重个数 < k"时抛
  `ValueError: Fewer non-zero entries in p than size`（如多选权重 `[0,0,1]` 而要选 2 个）。
  现自动改走带零权重下限的 A-Res 路径。
- **权重配置写入语义三处不一**：`gui/app.py` 的两处 `clear()+update()` 与
  `gui/controller.py` 的裸 `update()`（合并，会让上一份配置的题号静默残留）
  全部改走 `apply_weight_config(cfg, replace=True)`，与 CLI 一致。
- **孤儿 `running` 批次会被当作可续传**：进程被强杀 / 断电时收尾代码根本没跑，
  `runs` 行永停 `running`，而 `find_resumable_run` 把它算作可恢复 ——
  下次启动会提示续传一个页面与浏览器状态完全未知的批次。
  新增 `SubmissionHistory.reap_stale_runs()`，CLI 与 GUI 启动时各调一次
  （60 分钟阈值，避免误杀另一个进程正在跑的批次）。
- **`driver.quit()` 失败导致浏览器进程孤儿化**：CLI 侧现会强杀 WebDriver
  服务进程并留一行日志；`driver_factory` 补上两处
  "驱动已建好、初始化步骤随后失败"的回收窗口（UC 回退路径此前每失败一次
  就泄漏一个真实 Chrome 窗口）。
- **SQLite 并发与重复全表扫描**：连接现启用 WAL + 显式 `busy_timeout`；
  迁移改按 `PRAGMA user_version` 记账，v2.2 那次含全表
  `DELETE ... NOT IN (SELECT MAX(id) ...)` 的去重只在真正需要升级的老库上跑一次，
  不再每次开库（GUI 每点一次历史 Tab）都重扫。
  唯一索引创建失败也不再静默吞掉，改为 `logger.warning`。
- **`sqlite3.Cursor.lastrowid` 可能为 None** 却直接 `int(...)`：
  现由 `_require_lastrowid()` 给出可定位的错误信息。
- **停止按钮响应延迟**：`human_pause` 新增 `abort_check`，轮间停顿
  （最长 20s、此前是一次性 sleep）改为分片睡眠并逐片询问，
  由 `run_batch(stop_check=...)` 透传。

### 安全

- **最后一处未转义的 JS 插值已消除**：`click_option_script` 的 `q` / `choice`
  改走 `json.dumps` 成 JS 字面量，selector 在 JS 运行时拼接。
  审计确认此前不可利用（detection 把选项值 parseInt 成整数），
  但那道边界依赖上游数据形状 —— 现在不依赖了。
  配套新增"值不得逃出字面量"的用例，并把 selector 拼接位置写成断言。

### 新增（测试与门禁）

- **E2E 现在真的提交**：mock 问卷新增 1 道题（第 11 题，2~10 分量表）与一段
  模拟问卷星 AJAX 提交的 JS（URL 不变、延迟渲染成功文案、记录点击次数）。
  E2E 从 2 项增至 **5 项**，新增覆盖：`run_one_submission` 完整链路、
  提交恰好一次、URL 读取抖动不得触发重点击、`--no-record-text` 落盘为 NULL。
  **它当场抓到本会话引入的一次回归** ——
  `input[name='q' + q + '']` 是合法 JS（`node --check` 过得去）但运行时报
  非法 CSS selector。这条经验已写进 README：语义级错误只有真浏览器能兜。
- **pyright 门禁**：新增 `pyrightconfig.json`（basic / py310 / 纳入 `src/` 与入口脚本）。
  `src/` 现为 **0 error 0 warning**，无需 baseline。达成它顺手修掉 10 条真实类型问题，
  并删掉 4 处已无对象的 `# type: ignore`。
- **覆盖率地板**：CI 加 `--cov-fail-under=43`（实测 44%），只许上调；
  README 新增「已知缺口」表，诚实列出 `logging_setup.py` 0%、
  `driver_factory.py` 9%、`gui/` 13~35% 等现状。
- **`requirements-dev.txt`**：钉住 pytest / pytest-cov / ruff 版本
  （此前 CI 用 `pip install pytest ruff` 不钉版本，门禁口径随上游发版漂移）。
- `tests/test_pipeline_waits.py`（6 项）：`_wait_for_questions` 与人工介入锁的
  契约，含"不传锁时同样场景必须超时"的对照组，避免把"暂停"测成"永不超时"。
- `tests/test_history.py` 新增 5 项：迁移不重复执行（用触发器计数证明）、
  孤儿批次改判、阈值内不误杀、WAL 与 busy_timeout 生效。
- `tests/test_utils.py` 新增 `abort_check` 用例；GUI 测试改用 stub host
  而非真实 `tk.Tk()`（同进程反复建销 Tcl 解释器会在 Windows 间歇性 TclError，
  用它当测试基座只会得到一套随机变红的用例），运行时间从 7.2s 降到 0.3s。

### 已知缺口（未在本轮处理）

- `gui/` 的 33 条 pyright 诊断（Tkinter 子类赋值风格为主），纳入门禁需先做
  一轮纯风格改造。
- `models.py` 的 4 个题型 dataclass **判定为不迁移**（理由已写进模块 docstring），
  保留为契约文档；漂移隐患已消除。
- 4 个入口脚本级的 `argparse` 行为差异（GUI 与 CLI 的默认份数、默认浏览器
  来源不同）未统一。

## [2.5.0] - 2026-09-20

全面评估后的整改批次。重点是**四个已复现的正确性缺陷**——其中两个会直接造成
问卷站上的重复提交，一个会让用户 PII 默默落盘并处于可提交状态。

### 修复（P0）

- **CLI `--resume` 此前是静默空操作**：`main()` 算出 `resume_run_id/resume_done/resume_fail`
  并打印续传横幅，却一个都没传给 `run_batch`，实际从第 1 份重跑新批次。
  后果是在问卷站上重复提交、历史裂成两条、旧行永停 `interrupted`。
  现补齐转发，并顺带修正两处同源缺陷：续传沿用上次计划总份数（此前会按默认 17 重新规划）、
  从批次快照恢复权重配置（此前仅 GUI 有、CLI 从未实现）。
  > 同时勘误：2.4.0 条目所称「CLI `--resume` 断点续传读取侧落地」并不成立，读取侧接线在本版本才完成。
- **提交成功之后仍可能整体重试，导致同一份问卷被二次提交**：
  `_do_one_submission_core` 在判定成功后裸调 `driver.switch_to.default_content()`，
  提交跳转使该调用抛 `WebDriverException` 时，会冒泡进
  `run_one_submission` 的 `@retry_with_backoff` 把整份问卷重填重交；
  `find_and_click_submit` 整体被 `@js_execute_retry(max_attempts=3)` 包住，
  而有副作用的点击与其后的 URL 确认混在同一重试区域内，最坏点击 6 次。
  现拆为 `_click_submit_button`（可安全重试，点击即返回）+ 重试区外的效果确认，
  成功路径的清理不再可能上抛。回归测试实测旧代码点击 **4 次**。
- **GUI 无条件把填空题原文写入 SQLite**：`no_record_text` 在 `gui/` 里根本不存在，
  而 GUI 默认启用 `data/history.db`。现新增「🔒 不记录填空文本」开关并**默认开启**，
  透传至 `run_one_submission`。
- **`.gitignore` 未覆盖任何运行产物**：`data/history.db`（含填空原文）、
  `configs/*.json`（含用户写的姓名/手机/邮箱候选池）、导出 CSV 全部处于可提交状态。
  现补 `data/`、`configs/`、`*.db`、`*.sqlite*`、`*.csv`。
- **非法权重会让整批任务在第一道题崩掉**：全 0 权重在 numpy 分支除零
  （`answering.py` 缺失 `answering_v2` 早已修过的守卫），NaN/Inf 权重使
  `random.choices` 抛 `ValueError`——两者都不在 `TRANSIENT_DOM_EXCEPTIONS` 内。
  现统一降级为等权重并留一行可见日志；CLI 侧 `--config` 改为**加载即校验、不通过即拒绝运行**
  （此前 CLI 完全不调 `validate_weight_config`）。
- **`set_scale_script` 在 `scale_max=None` 时输出语法非法的 JS**（`var scaleMax = ;`），
  触发 `JavascriptException` → 重试 3 次 → 该题记失败。现输出 `null`，
  正好命中 JS 里已有的 `if (!scaleMax) scaleMax = items.length` 兜底。

### 修复（P1）

- **单轮异常不再终止整批**：CLI/GUI 此前只接 `InvalidSessionIdException`，
  一次常见的 `TimeoutException` 就会 `mark_crashed` → 批次记 `failed` →
  `find_resumable_run` 拒绝续传，前面已成功的份数被静默丢弃。
  现降级为该份失败并继续，`NoSuchWindowException`（用户手关窗口）纳入浏览器重建分支。
- **关闭 GUI 窗口不再孤儿化浏览器**：无 `WM_DELETE_WINDOW` 处理且 `_run_loop` 是
  daemon 线程，窗口一关其 `finally` 根本不执行 —— 既漏 `driver.quit()`，
  也把 `runs` 行永久留在 `running`（而 `running` 被当作可续传，给出错误的续传）。
  现请求停止 → join（上限 30s）→ 关闭历史库连接 → 销毁窗口。
- **验证码人工介入提示不再能挂死整批**：`force_focus()` 在 worker 线程上调用同步模态
  `MessageBoxW`，无人点确定则永久阻塞，且 Win32 模态框吃不到 Ctrl+C、GUI 停止按钮也打不断。
  现改为守护线程弹窗 + `FindWindowW`/`WM_CLOSE` 定时自动关闭，等待上限交还给
  `wait_for_manual_verification` 自己的 `timeout_seconds`。实测调用返回 1.1ms。
- **`HistoryPanel.get_db()` 每次调用新建且从不关闭连接**：每次构造都会重跑含全表
  `DELETE ... NOT IN (SELECT MAX(id) ...)` 的迁移，把一次全表扫描放到 Tk 主线程上；
  连接句柄持续泄漏；且读写分属不同连接使 `SubmissionHistory` 内部那把
  「串行化所有 DB 操作」的锁完全失效。现改为进程内单实例缓存 + `close_db()`。
- **`src/models.py`（纯数据层）反向依赖 Selenium 栈**：`import src.models` 会连带加载
  100+ 个 `selenium.*` 模块。`SubmitOutcome` 及三个常量已上移到 `models.py`，
  `interactions/submit.py` 反向再导出以保持既有调用点不变。
- **崩溃批次不再被误标为可续传**：GUI 收尾时只要 `stop_flag` 置位就走 `mark_interrupted`，
  忽略 `crash_message`——「用户点了停止、在途那轮又抛了异常」会被记成 `interrupted`
  并丢掉崩溃信息。现与 `RunState.history_status()` 一致：崩溃优先于中断。
- **`find_resumable_run` / `query_runs` 缺排序兜底**：`started_at` 由 `datetime('now')`
  写入、**只有秒级精度**，同秒内建的多个批次排序不确定，`LIMIT 1` 可能挑到旧批次。
  现补 `id DESC` 兜底；回归测试实测旧代码在 5 个同秒批次里挑中了 id=1 而非 5。
- **`driver.quit()` 失败被静默吞掉**：改为 `_quit_quietly()` 留一行日志，
  使孤儿浏览器进程至少可诊断（长批次内存堆积后 quit 恰恰最容易失败）。

### 变更

- **`apply_weight_config` 新增 `replace` 参数**：此前同一操作在三处入口语义不同
  （`config_io` 合并 / `gui/app` 替换 / `gui/controller` 合并），同一个 `--config`
  文件在 CLI 与 GUI 会产生不同分布。CLI `--config` 与续传快照恢复现统一为**整体替换**。
- **`ruff.toml` 增开 `F401/F841/F541`** 并清理存量 25 处告警。理由是把
  「参数算了却没传」这类零误报缺陷纳入 CI——`--resume` 静默失效正是 `F841` 一条就能拦住的。
- **`target-version` 由 `py39` 改为 `py310`**，README 的「Python 3.9+」同步改为 3.10+；
  此前 README、ruff 目标版本与 `@dataclass(slots=True)` 的 3.10 真实下限三者互相矛盾。
- **CI 改用 `-m "not integration"` 取代 `--ignore`**，并新增非阻塞 `e2e` job；
  主测试矩阵扩展为 `3.10` + `3.13`。E2E 此前被按路径硬关掉，而它本身就会在缺浏览器时自 skip。
- 验证码提示框增加 `MB_SETFOREGROUND | MB_TOPMOST`，并支持 `auto_close_seconds`。

### 新增（测试）

- `tests/test_cli_main.py`（9 项）：**走 `main()` 的入口接线测试**。
  旧套件全部直接调 `run_batch`，所以「argparse 解析出来了但没往下传」这一整类 bug 不可见 ——
  这正是 `--resume` 存活的原因。经变异测试验证：移除修复后 4 项立即转红。
- JS 语法真值校验：`_SCRIPT_CASES` 覆盖 8 个脚本生成器的边界输入，
  `node --check` 实际解析每段产出的 JS（本机无 node 时降级为退化片段检测，仍然有效）。
  新增元测试确保后续新增的 `*_script` 生成器不会漏出这道防线。
  同时修正 `test_js_scripts.py` 中把 `var scaleMax = ;` **锁进断言**的 bug-certifying 用例。
- `run_batch` 批次韧性：单轮 `TimeoutException` 后仍跑满剩余份数、
  `NoSuchWindowException` 重建浏览器继续（2 项）。
- 点击次数守卫：`TestNoDoubleClickOnWaitFailure`（2 项），含「基线 URL 读不到时不得白记一次成功」。
- 权重清洗：`TestWeightsUsable`（4 项），含 v1/v2 生成器端到端只降级不抛异常。
- 排序稳定性：同秒内 5 个批次的 `query_runs` 与 `find_resumable_run` 兜底（1 项）。
- **首批 GUI 测试** `tests/test_gui_run_loop.py`（v2.5 起 4 项，v2.6 扩到 8 项）：`gui/` 此前零覆盖（约占生产代码 41%），覆盖参数透传（lock / no_record_text）、单轮异常不终止整批、崩溃优先于中断的收尾优先级；无可用显示时整模块自动 skip。
- 离线套件从 207 → **256 项**，全量 **258 项**通过。

## [2.4.0] - 2026-09-07

### 修复

- 修复 v2.3 重构引入的三处 P0 集成回归：
  - `run_one_submission` 必传的 `lock` 参数在 CLI / GUI 两个调用点均漏传，导致 CLI 首次提交即 `TypeError`；
  - `gui/controller.py` 从错误模块导入 `detect_questions` 等符号（实际位于 `src.detection` / `src.verification`），且引用不存在的 `src.utils.qr` 包，「探测题目 / 扫码导入」功能静默失效；
  - `gui/history_panel.py` 引用不存在的列名（`ok_count` / `q_number` / `q_type` / `recorded_at` / `note`）且对 `sqlite3.Row` 误用 `.get()`，历史记录 Tab 无法刷新、导出与清理。
- 提交效果超时不再被误判为成功（保持 2.2 的三态语义并在 2.4 中验证回归）。

### 新增

- CLI `--resume`：断点续传读取侧落地——复用旧 runs 行、成功/失败计数绝对累计、提交序号接续编号；
- CLI `--log-file`：可选 logging 文件日志（新增 `src/logging_setup.py`）；
- `RunState.mark_crashed()` 崩溃语义：未捕获异常的批次在 history 记为 `failed`，不再误标 `finished` 污染成功率；
- `tests/test_cli_batch.py`：批处理主链路冒烟测试（假驱动打通 run_batch，守护 lock 传参等调用方回归）；
- `tests/test_history_gui_contract.py`：GUI ↔ history schema 契约测试，锁定历史面板消费的字段名；
- 工程设施：`pytest.ini`、`conftest.py`、`ruff.toml`、GitHub Actions CI。

### 变更

- GUI 轮间停顿统一为与 CLI 相同的高斯分布，移除均匀随机的 `ROUND_INTERVAL_MIN/MAX`；
- 默认问卷 URL 置空，CLI `-u/--url` 必填（不再内置真实线上问卷）；
- GUI 版本号改由 `src.__version__` 提供，消除版本漂移；
- 单一真相收敛：题型别名（`models.QUESTION_TYPE_ALIASES`）、提交按钮选择器（`_scripts.SUBMIT_SELECTORS`）、浏览器状态清理（`browser.cleanup_browser_state`）；controller 内重复的数题 JS 合并；Edge 驱动工厂复用 `_apply_stealth_cdp`；
- README 重写为标准结构，版本历史移至本文件（CHANGELOG.md）。

## [2.3.0] - 2026-08-23

### 新增

- `src/models.py`：`QuestionType` 题型枚举 + `QuestionData` / `AnswerData` / `SubmitResult` / `WeightConfigEntry` 数据类（`from_dict` / `as_dict` 双向兼容）；
- CLI / GUI 共用的 `RunState` 批次状态对象，状态判定下沉到 `history_status()` / `history_error_message()`；
- `src/exceptions.py` 异常分层：`TRANSIENT_DOM_EXCEPTIONS`（可重试）与 `NON_RECOVERABLE_BASE_EXCEPTIONS`（永不吞），统一 `format_exc_log` 日志格式。

### 变更

- 模块化拆分：`src/interactions/`（按题型）、`src/pipeline_stages/`（按阶段）、`gui/` 面板化（theme / widgets / history_panel / weight_panel / log_view / controller）；
- 布尔命名统一 `is_` / `has_` / `should_` / `use_` 前缀，README 增加术语表。

## [2.2.0] - 2026-08-23

### 修复

- 提交结果三态（`success` / `failed` / `unknown`）：效果超时不再被误判为成功，污染成功率与历史数据；
- `answers` 表幂等写入：`(run_id, submission_index, question_number)` 唯一索引 + `INSERT OR REPLACE` + DELETE+INSERT 兜底，重试不再产生重复答案；老库自动去重迁移；
- CLI `Ctrl+C` 后批次状态记为 `interrupted`（此前为 `running`/`finished`），可被续传正确识别。

### 变更

- 权重配置校验增强：NaN / Inf / 全 0 权重 / choices 长度不匹配 / count 分布一致性 / scale 与 matrix 行长度匹配；
- 新增 `--no-record-text`（隐私：填空文本不落盘）、`--target-success` / `--max-attempts`（厘清「目标成功份数 vs 总尝试次数」）；
- 依赖锁定：`selenium==4.39.0`、`numpy==2.2.4`。

## [2.1.0] - 2026-08-22

### 新增

- 单次提交内断点续填：`detect_answered_questions` 扫描 DOM 已填状态，重试时跳过已答题；
- 跨进程断点续传：`interrupted` 状态 + `find_resumable_run` + GUI 恢复对话框（从第 K+1 份继续）；
- 权重快照持久化：`runs.weight_config_json` 列（自动迁移）、续传时反序列化回填 `WEIGHT_CONFIG` 与 GUI 表格。

## [2.0.0] - 2026-08-23

### 新增

- 六类题型全覆盖：单选 / 多选 / 下拉 / 量表 / 填空 / 矩阵单选，填空题字段自动识别（姓名 / 手机 / 邮箱 / 年龄 / 地址 / 公司）；
- JSON 权重配置导入导出（schema 2.0）与运行时热更新；
- SQLite 运行历史（runs + answers 双表）与全库统计、CSV 导出、过期清理；
- GUI 全面适配：双 Tab（配置 / 历史记录）、探测题目、权重表格编辑。

## [1.0.0] - 2026-07-03

### 首个可用版本

- Edge Stealth 反检测批量填写，单选 / 多选加权随机作答，基础验证码检测与 CLI 批量循环。
