# BoardBlocks 飞线计划

> 把开发板拆成积木，再拼成你的板。

**BoardBlocks** 是一个独立运行的模块化开发板设计 Agent。它把需求、主控、IO、电源、选型、原理图、PCB、制造包和上电测试拆成可组合的流程，让新手能拼、专业人能控。

- 项目名：**BoardBlocks 飞线计划**
- 版本：**0.1.0-alpha.1**
- 形态：独立本地 Agent + WebUI；一行命令启动
- 模型：用户自备 API Key，支持 DeepSeek / OpenAI-compatible 服务
- EDA：嘉立创 EDA 专业版 CLI 与 `.eprj3`
- 当前阶段：**P1 模型规划 → 选型 → 查手册 → 逻辑原理图**

## 为什么叫“飞线计划”

“飞线”在硬件里是把断开的点连起来；在这里也是把需求、模块、文档和验证流程连成一条可执行路径。它既指模块之间的连接，也保留硬件调试时 0Ω/飞线的真实含义。

## P1 WebUI

![BoardBlocks P1 · real lceda-pro schematic draft](docs/images/p1-eda.png)

```powershell
python -m pip install -r requirements.txt
python run.py
# http://127.0.0.1:8765
```

当前 P1 已可运行：

- 9 阶段流程：需求、主控、IO、电源、选型、原理图、PCB、制造包、上电测试
- 新建项目 → 输入需求 → 模型规划 → 自动跑到**原理图阶段**结束
- **没有主控白名单**：模型根据需求决定主控；AT89C51 / ESP32-S3 / 其他型号都可以进入规划
- 规划结果落到 `agent_plan.json`；选型和原理图各有一个独立 `agent_review.json`
- 选型：生成 BOM，标注 `VERIFIED` / `NEEDS_REVIEW`
- **嘉立创库核对**：`lceda-pro` 系统库多关键词查询，结果写入 `library_check.json`；缺料给出替代候选/询问用户
  - 例：`LCD1602A` 可匹配 `LCM1602K-NSW-BBW` 模块；`AT89C51` 可给出 `AT89C2051` / `AT89S52` 候选
  - 示例型号不是用户约束：模型可以选择别的显示/RTC，库核对只对实际 BOM 负责
- 查阅手册：真实下载 datasheet PDF，抽取页数/事实，写入 `datasheet_facts.json`
- 原理图：生成逻辑 `schematic.netlist.json`、可读网络视图 `schematic.svg`、设计检查
- **真实嘉立创 EDA 原理图草稿**：`eda_schematic.svg` + `eda_erc.json` + `eda_manifest.json`
  - 真实调用 `lceda-pro` 创建原理图页、放置库器件、加电源/地标记、连关键网络并导出 SVG
  - 当前核心器件：8051 MCU、DS1302、LCM1602；示例工程使用 `STC89C51RC` 作为 `AT89C51` 的库替代
  - 第二页已加入外围器件：Y1/C3/C4 晶振电容、R1/C5 复位、SW1 按键、Q1/D1/D2 蜂鸣器/LED、F1/J1 电源入口、J2 ISP
  - 核心页 8 条关键连线使用独立通道，避免共用中点重叠
  - 外围页目前是**器件放置 + 23 个网络端口**，不是完整布线；完整全板连线/手工编辑是下一阶段
- 对话框下方运行状态条：模型 / 推理档位 / 轮次 / 步骤 / tok/s / token / 缓存命中 / 上下文估算
- “本轮权限” popover：项目读写、EDA 探测、EDA 写入、模型 API、网络、安装、下载
- DeepSeek / OpenAI-compatible 模型设置
- EDA 安装检测与 `doctor` 探测

## 真实模型链路

以 AT89C51 万年历项目为例：

1. Intake 把需求交给规划 Agent；
2. 规划 Agent 返回 MCU、IO、电源、板框、BOM、`REF.PIN` netlist；
3. 工具检查主控/器件是否出现在 netlist；
4. datasheet 服务下载 AT89C51、DS1302 手册并抽取事实；
5. 选型审查 Agent 和原理图审查 Agent 独立找错；
6. 流程停在原理图，等待用户确认。

这些步骤不是“固定模板套结果”：模型输出会改变 MCU、BOM、网络和审查结论；工具负责拒绝明显不一致的结果。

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

P1 现在已经有一张**真实由 `lceda-pro` 生成并导出的两页原理图草稿**：核心页 3 个库器件 + 8 条关键连线；外围页 12 个外围器件 + 23 个网络端口；真实 EDA ERC 返回。但它仍不是完整全板原理图：BOM 尚有 C1/C2/R2/R3/R4/D3/BT1/测试点/其余按键未画入，外围页也尚未完整布线。手工编辑和完整 ERC/DRC/Gerber 是下一阶段。

库核对目前是**警告 + 询问**：缺料会显示候选/缺失并提示用户，但不会强行阻断流程。下一步把它升级为必须确认的阻塞门，并支持在 WebUI 里选择替代料或上传封装/引脚定义。

## 设计文档

- [系统设计方案](docs/design.md)

## 和 FirstLight 的关系

同目录下的 `FirstLight` 是上一轮技术验证原型，仅保留为 EDA CLI / 网表解析的参考，不属于本项目运行时，也不会混入 BoardBlocks 的品牌与仓库结构。BoardBlocks 以本目录为根。
