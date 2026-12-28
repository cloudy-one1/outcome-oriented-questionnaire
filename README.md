<div align="center">

# 🧪 WJX AutoFill · 问卷星自动填写工具

**丢进一张问卷链接，带回一批带逐题回执的测试答卷。**

Python + Selenium · 九类题型 · Web 控制台与 CLI 共用同一套配置和执行引擎

[![Version](https://img.shields.io/badge/Version-4.5.0-brightgreen.svg)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![CI](https://github.com/cloudy-one1/outcome-oriented-questionnaire/actions/workflows/ci.yml/badge.svg)](https://github.com/cloudy-one1/outcome-oriented-questionnaire/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

<br>

[![WJX AutoFill 操作演示，点击观看完整版](docs/promo-teaser.gif)](docs/promo.mp4)

[`⚡ 快速开始`](#快速开始) · [`🧭 配置指南`](docs/config.md) · [`⌨️ 命令行参考`](docs/cli.md) · [`🔍 结果解读`](#如何读懂运行结果) · [`📜 更新日志`](CHANGELOG.md)

[▶ 观看完整演示（MP4）](docs/promo.mp4)

</div>

> [!IMPORTANT]
> 仅用于自有或已获授权的测试问卷。自动生成的答卷属于合成数据，请与正式回收数据分开保存。程序可以向平台实际提交答卷，首次试用建议开启「人工提交」。

<div align="center">

```
 问卷链接  →  探测题目  →  配置权重  →  执行批次  →  逐题回执
   ① 开始       ② 控制台     ③ 预设      ④ 运行      ⑤ 核对
```

</div>

---

## 快速开始

> ⚡ 三步跑通本地控制台。需要 **Python 3.10+** 和 **Microsoft Edge 或 Google Chrome**，命令适用于 Windows PowerShell。已有源码时，直接跳到第 ② 步。

| ① 获取源码 | ② 安装并打开控制台 | ③ 核对一份答卷 |
|:---:|:---:|:---:|
| 克隆仓库，进入项目 | 三条命令，控制台自动打开 | 在历史里看到逐题回执 |

### ① 获取源码

```powershell
git clone https://github.com/cloudy-one1/outcome-oriented-questionnaire.git
cd outcome-oriented-questionnaire
```

### ② 安装并打开控制台

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_web.py --open-browser
```

> 🔎 控制台仅监听本机。若浏览器没有自动打开，访问终端打印的 `http://127.0.0.1:<端口>/`。下次启动只需执行最后一行；需要固定端口时，在命令末尾加上 `--port 8765`。

### ③ 核对一份测试答卷

1. 输入测试问卷地址，选择浏览器，点击 **探测题目**。对照问卷检查题干、题型和选项，尤其留意改过顺序的题目。
2. 将提交份数设为 **1**，勾选 **人工提交**，点击 **开始运行**。多页问卷可在运行日志中查看每页的题号和翻页结果。
3. 在问卷窗口核对填写内容。如果只想检查页面，点击控制台的 **停止**；需要验证收卷流程时，再手动提交并核对问卷后台。
4. 打开 **历史记录**，选择刚才的批次，查看逐题填写回执或导出 CSV。

> [!CAUTION]
> **关闭控制台标签页不会终止任务。** 要中止运行，请点击「停止」；此操作不会撤回已发出的提交。

---

## 功能概览

> 🧩 五项核心能力，共用同一套配置结构：

| 🔍 **题型识别**<br>九类题型：单选、多选、下拉、填空、量表（含 NPS）、矩阵单选、矩阵多选、矩阵量表、排序 | 🧩 **配置复用**<br>Web 与 CLI 共用 JSON 配置，导入后可按题干和选项结构核对，避免插题或换序后套用错误的预设 |
|:--|:--|
| 🎲 **测试数据**<br>按选项权重生成答案，支持合成身份字段、批次配额、答卷回放和信度分析 | 📄 **分页检查**<br>逐页记录题号与填写回执，翻页失败或「下一页」与末页判定冲突时停止批次并记录原因 |
| 🗂️ **批次管理**<br>查看实时进度、恢复中断批次、按批次查询历史、筛选明确成功的答卷并导出 CSV | 💡 **不确定适不适合你？**<br>30 秒判断，见文末 [不在本工具范围内](#不在本工具范围内) |

### 权重 vs 配额，一次想清楚

> 🎲 假设一道单选题有两个选项，权重为 `[3, 1]`，共测试 20 份：

| | 普通权重 | 配额模式 |
|:--|:--|:--|
| 结果 | 每份选择第一项的概率是 75%，最终次数在 15 份上下**波动** | 若这道题每份都作答且整批 20 份明确成功，目标计数**恰好**是 15 份和 5 份 |
| 适合 | 模拟真实分布 | 校准特定选项的入选率 |

配额按题统计，不能据此推断不同题目之间的组合比例。多选题只有在每份固定勾选数量时才支持入选率校准。详见[题型配置](docs/config.md#各题型的关键字段)和 [JSON 示例](examples/weight_config.example.json)。

---

## 如何读懂运行结果

> 🔍 **一份答卷有 20 条题目记录，只说明程序尝试过这些题。** 判断问题出在哪里，需要分别看逐题回执、翻页日志和整份答卷的提交结果：

```
填写回执「未确认」  →  尝试填写，未确认成功          →  对照题号检查页面上的实际选项或文本
填写回执「未记录」  →  未保存回执，升级前历史          →  保留原记录，无法推断当时是否填入
[分页] 停止        →  翻页冲突或未确认新题            →  核对停止页面的题号与必填提示
OK                →  观察到提交成功信号              →  最终收卷数量以问卷后台为准
FAIL              →  本次运行判定失败                →  查看该次日志中的失败步骤
UNKNOWN           →  无法确认平台是否收到答卷        →  先核对后台，避免重复提交
```

`UNKNOWN` 会计入界面的失败数，历史记录中仍单独标记为未知。CSV 用 `write_status` 表示逐题填写回执，`answer_source` 表示答案来源，`final_status` 表示整份答卷的提交结果。详见[历史与导出](docs/cli.md#历史与导出)。

---

## 命令行与可选功能

> ⌨ 一行命令拿到完整用法：

```powershell
.\.venv\Scripts\python.exe run_cli.py --help
```

命令行默认使用 Edge，省略 `-n` 时默认尝试 17 份。需要人工核对时使用 `--manual-submit`。通过 `pip install -e .` 安装后，也可在该 Python 环境中使用 `wjx-web` 和 `wjx-fill`。

| 你想做的事 | 依赖或文档 |
|:--|:--|
| 📷 从二维码图片读取地址 | 安装 `opencv-python` |
| 📈 读取 Excel（`.xlsx`）回放文件 | 安装 `openpyxl`（CSV 文件无需此依赖） |
| 🔁 恢复中断的批次 | [断点续传](docs/cli.md#断点续传) |
| 📊 查看统计选项与适用条件 | [统计与数据类开关](docs/cli.md#统计与数据类开关) |

---

## 运行环境与隐私

| 🔐 **浏览器行为** | ⚙ **配置与历史** |
|:--|:--|
| 模拟鼠标操作、随机停顿与浏览器指纹调整；测试时请记录浏览器和运行模式，以便复现 | 默认保存在项目下的 `configs/` 和 `data/history.db`；Web 控制台可用环境变量 `WJX_USER_DATA_DIR` 更改数据根目录 |
| 📝 **填空文本** | 🏠 **访问范围** |
|:--|:--|
| Web 控制台默认不写入历史库；CLI 启用历史记录后默认保存文本，可用 `--no-record-text` 关闭（只影响本地记录，页面仍会填写相应内容） | 仅限本机；控制台没有登录鉴权，请勿将端口转发到局域网或公网；分享日志、配置或导出文件前，请移除问卷地址和个人信息 |

完整说明见[安全说明](SECURITY.md)。

---

## 开发与测试

> 🛠 在已安装运行依赖的环境中执行：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest tests -m "not integration" -q   # 离线套件
.\.venv\Scripts\python.exe -m pytest tests -m integration -q          # 真实浏览器
```

第一组测试可离线运行；第二组使用真实浏览器加载本地模拟问卷和控制台，验证页面交互、分页与历史记录。线上模板可能随平台更新而变化，自动化测试无法保证每份问卷都兼容。

🏛 [架构说明](docs/architecture.md) · 📏 [测试覆盖范围](docs/coverage.md) · 🤝 [贡献指南](CONTRIBUTING.md)

---

## 30 秒判断：这个工具适合你吗？

| 问自己 | ✅ 是 | ❌ 否 |
|:--|:--|:--|
| 你的问卷在**桌面版**网页上？ | 继续往下看 | 移动端模板不在支持范围，直接停止 |
| 你需要的是**合成测试数据**，而非真实回收？ | 继续往下看 | 本工具不产生真实样本，请另寻方案 |
| 你愿意**先核对再自动提交**？ | 建议开启「人工提交」 | 也可以全自动，但首次务必人工 |

## 不在本工具范围内

当前面向问卷星桌面网页。移动端模板、其他问卷平台、自动识别验证码、代理池和并发执行不在支持范围内。具体说明见[项目范围](docs/scope.md)。

## 免责声明

使用前请确认问卷授权范围并遵守平台规则。合成答卷不能作为真实受访者的反馈，预设的答案分布和信度指标也不能证明样本具有代表性。回放已有答卷时，请确认具备相应的数据使用权限。

<div align="center">

**本项目采用 [MIT 许可证](LICENSE)。**

</div>
