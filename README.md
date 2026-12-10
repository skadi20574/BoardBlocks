# BoardBlocks 飞线计划

> 把开发板拆成积木，再拼成你的板。

**BoardBlocks** 是一个独立运行的模块化开发板设计 Agent。它把需求、主控、IO、电源、选型、原理图、PCB、制造包和上电测试拆成可组合的流程，让新手能拼、专业人能控。

- 项目名：**BoardBlocks 飞线计划**
- 形态：独立本地 Agent + WebUI；一行命令启动
- 模型：用户自备 API Key，支持 DeepSeek / OpenAI-compatible 服务
- EDA：嘉立创 EDA 专业版 CLI 与 `.eprj3`
- 当前阶段：**P1 需求 → 选型 → 查阅手册 → 原理图网络表**

## 为什么叫“飞线计划”

“飞线”在硬件里是把断开的点连起来；在这里也是把需求、模块、文档和验证流程连成一条可执行路径。它既指模块之间的连接，也保留硬件调试时 0Ω/飞线的真实含义。

## P1 WebUI

![BoardBlocks P1 WebUI](docs/images/p1-sourcing.png)

```powershell
python -m pip install -r requirements.txt
python run.py
# http://127.0.0.1:8765
```

当前 P1 已可运行：

- 9 阶段流程：需求、主控、IO、电源、选型、原理图、PCB、制造包、上电测试
- 新建项目 → 输入需求 → 自动跑到**原理图阶段**结束
- 选型：从显式目录生成 BOM，标注 `VERIFIED` / `NEEDS_REVIEW`
- 查阅手册：下载 datasheet PDF、抽取页数/事实，写入 `datasheet_facts.json`
- 原理图：生成逻辑 `schematic.netlist.json`、可读网络视图 `schematic.svg`、设计检查
- 对话框下方运行状态条：模型 / 推理档位 / 轮次 / 步骤 / tok/s / token / 缓存命中 / 上下文估算
- “本轮权限” popover：项目读写、EDA 探测、EDA 写入、模型 API、网络、安装、下载
- DeepSeek / OpenAI-compatible 模型设置
- EDA 安装检测与 `doctor` 探测

## Key 存储

模型 Key 使用 **Windows DPAPI** 加密，存放在当前 Windows 用户目录：

```text
%LOCALAPPDATA%\BoardBlocks\settings.json
```

- 不写入仓库、不写入项目产物、不打印到日志。
- 重启服务、更新代码不会清除 Key。
- 解密绑定当前 Windows 用户；换用户/换机器无法解密。
- 设置页会显示 `Windows DPAPI（绑定当前 Windows 用户）` 与持久化状态。
- 这是本机加密，不是云端密钥托管；请自行保护 Windows 账号。

## 当前边界

P1 的“原理图”是**逻辑 netlist + 可读网络视图**，不是可直接制造的 EDA `.eprj3` 原理图。真实 EDA 工程写入、ERC/DRC、Gerber 仍在下一阶段。

## 设计文档

- [系统设计方案](docs/design.md)

## 和 FirstLight 的关系

同目录下的 `FirstLight` 是上一轮技术验证原型，仅保留为 EDA CLI / 网表解析的参考，不属于本项目运行时，也不会混入 BoardBlocks 的品牌与仓库结构。BoardBlocks 以本目录为根。
