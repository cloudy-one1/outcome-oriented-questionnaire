# WJX AutoFill · 问卷星自动填写工具

[![Version](https://img.shields.io/badge/Version-4.5.0-brightgreen.svg)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![CI](https://github.com/cloudy-one1/outcome-oriented-questionnaire/actions/workflows/ci.yml/badge.svg)](https://github.com/cloudy-one1/outcome-oriented-questionnaire/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

WJX AutoFill 是一款基于 Python 和 Selenium 的问卷星自动化工具，可识别题型、按配置生成测试答卷，逐页检查填写和提交结果。本地 Web 控制台和命令行共用同一套配置与执行引擎。

[快速开始](#快速开始) · [配置指南](docs/config.md) · [命令行参考](docs/cli.md) · [结果解读](#如何读懂运行结果) · [更新日志](CHANGELOG.md)

[![WJX AutoFill 操作演示，点击观看完整版](docs/promo-teaser.gif)](docs/promo.mp4)

[观看完整演示（MP4）](docs/promo.mp4)

> [!IMPORTANT]
> 仅用于自有或已获授权的测试问卷。自动生成的答卷属于合成数据，请与正式回收数据分开保存。程序可以向平台实际提交答卷，首次试用建议开启「人工提交」。

## 快速开始

需要 **Python 3.10+** 和 **Microsoft Edge 或 Google Chrome**。以下命令适用于 Windows PowerShell。已有源码时，直接在项目根目录执行第二步。

### 1. 获取源码

```powershell
git clone https://github.com/cloudy-one1/outcome-oriented-questionnaire.git
cd outcome-oriented-questionnaire
```

### 2. 安装并打开控制台

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_web.py --open-browser
```

控制台仅监听本机。若浏览器没有自动打开，访问终端打印的 `http://127.0.0.1:<端口>/`。下次启动只需执行最后一行。需要固定端口时，在命令末尾加上 `--port 8765`。

### 3. 核对一份测试答卷

1. 输入测试问卷地址，选择浏览器，点击 **探测题目**。对照问卷检查题干、题型和选项，尤其留意改过顺序的题目。
2. 将提交份数设为 **1**，勾选 **人工提交**，点击 **开始运行**。多页问卷可在运行日志中查看每页的题号和翻页结果。
3. 在问卷窗口核对填写内容。如果只想检查页面，点击控制台的 **停止**。需要验证收卷流程时，再手动提交并核对问卷后台。
4. 打开 **历史记录**，选择刚才的批次，查看逐题填写回执或导出 CSV。

**关闭控制台标签页不会终止任务。** 要中止运行，请点击「停止」。此操作不会撤回已发出的提交。

## 功能概览

| 功能 | 支持内容 |
| --- | --- |
| 题型识别 | 支持九类题型，包括单选、多选、下拉、填空、量表（含 NPS）、矩阵单选、矩阵多选、矩阵量表和排序 |
| 配置复用 | Web 与 CLI 共用 JSON 配置。导入后可按题干和选项结构核对，避免插题或换序后套用错误的预设 |
| 测试数据 | 按选项权重生成答案，支持合成身份字段、批次配额、答卷回放和信度分析 |
| 分页检查 | 逐页记录题号与填写回执。翻页失败或「下一页」与末页判定冲突时，停止批次并记录原因 |
| 批次管理 | 查看实时进度、恢复中断的批次、按批次查询历史、筛选明确成功的答卷并导出 CSV |

### 权重与配额有什么区别？

假设一道单选题有两个选项，权重为 `[3, 1]`，共测试 20 份。普通权重下，每份选择第一项的概率是 75%，最终次数会波动。开启配额后，如果这道题每份都作答且整批达到 20 份明确成功，目标计数为 15 份和 5 份。

配额按题统计，不能据此推断不同题目之间的组合比例。多选题只有在每份固定勾选数量时才支持入选率校准。详见[题型配置](docs/config.md#各题型的关键字段)和 [JSON 示例](examples/weight_config.example.json)。

## 如何读懂运行结果

**一份答卷有 20 条题目记录，只说明程序尝试过这些题。** 判断问题出在哪里，需要分别看逐题回执、翻页日志和整份答卷的提交结果。

| 看到的状态 | 含义 | 建议操作 |
| --- | --- | --- |
| 填写回执为「未确认」 | 程序尝试填写，但没有确认操作成功 | 对照题号检查页面上的实际选项或文本 |
| 填写回执为「未记录」 | 该条明细没有保存回执，例如升级前的历史记录 | 保留原记录，无法据此推断当时是否填入 |
| 日志出现 `[分页]` 并停止 | 页面结构与翻页按钮冲突，或翻页后未确认新题目 | 核对停止时所在页面的题号和必填提示 |
| `OK` | 程序观察到提交成功信号 | 需要确认最终收卷数量时，以问卷后台为准 |
| `FAIL` | 本次运行判定失败 | 查看该次日志中的失败步骤 |
| `UNKNOWN` | 无法确认平台是否已收到答卷 | **先核对后台，避免重复提交** |

`UNKNOWN` 会计入界面的失败数，历史记录中仍单独标记为未知。CSV 用 `write_status` 表示逐题填写回执，`answer_source` 表示答案来源，`final_status` 表示整份答卷的提交结果。详见[历史与导出](docs/cli.md#历史与导出)。

## 命令行与可选功能

```powershell
.\.venv\Scripts\python.exe run_cli.py --help
```

命令行默认使用 Edge，省略 `-n` 时默认尝试 17 份。需要人工核对时使用 `--manual-submit`。通过 `pip install -e .` 安装后，也可在该 Python 环境中使用 `wjx-web` 和 `wjx-fill`。

| 需求 | 依赖或文档 |
| --- | --- |
| 从二维码图片读取地址 | 安装 `opencv-python` |
| 读取 Excel（`.xlsx`）回放文件 | 安装 `openpyxl`，CSV 文件无需此依赖 |
| 恢复中断的批次 | [断点续传](docs/cli.md#断点续传) |
| 查看统计选项与适用条件 | [统计与数据类开关](docs/cli.md#统计与数据类开关) |

## 运行环境与隐私

- **浏览器行为**包含模拟鼠标操作、随机停顿与浏览器指纹调整。测试时请记录浏览器和运行模式，以便复现问题。

- **配置与历史**默认保存在项目下的 `configs/` 和 `data/history.db`。Web 控制台可通过环境变量 `WJX_USER_DATA_DIR` 更改数据根目录。
- **填空文本**在 Web 控制台默认不写入历史库。CLI 启用历史记录后默认保存文本，可用 `--no-record-text` 关闭。此设置只影响本地记录，页面仍会填写相应内容。
- **访问范围**限本机。控制台没有登录鉴权，请勿将端口转发到局域网或公网。分享日志、配置或导出文件前，请移除问卷地址和个人信息。详见[安全说明](SECURITY.md)。

## 开发与测试

在已安装运行依赖的环境中执行以下命令。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest tests -m "not integration" -q
.\.venv\Scripts\python.exe -m pytest tests -m integration -q
```

第一组测试可离线运行。第二组使用真实浏览器加载本地模拟问卷和控制台，验证页面交互、分页与历史记录。线上模板可能随平台更新而变化，自动化测试无法保证每份问卷都兼容。

[架构说明](docs/architecture.md) · [测试覆盖范围](docs/coverage.md) · [贡献指南](CONTRIBUTING.md)

## 不在本工具范围内

当前面向问卷星桌面网页。移动端模板、其他问卷平台、自动识别验证码、代理池和并发执行不在支持范围内。具体说明见[项目范围](docs/scope.md)。

## 免责声明

使用前请确认问卷授权范围并遵守平台规则。合成答卷不能作为真实受访者的反馈，预设的答案分布和信度指标也不能证明样本具有代表性。回放已有答卷时，请确认具备相应的数据使用权限。

本项目采用 [MIT 许可证](LICENSE)。
