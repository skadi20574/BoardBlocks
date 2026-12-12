# BoardBlocks 飞线计划

> 把开发板拆成积木，再拼成你的板。

**BoardBlocks** 是一个独立运行的模块化开发板设计 Agent。它把需求、主控、IO、电源、选型、原理图、PCB、制造包和上电测试拆成可组合的流程，让新手能拼、专业人能控。

- 项目名：**BoardBlocks 飞线计划**
- 版本：**0.1.0-alpha.2**
- 形态：独立本地 Agent + WebUI；一行命令启动
- 模型：用户自备 API Key，支持 DeepSeek / OpenAI-compatible 服务
- EDA：嘉立创 EDA 专业版 CLI 与 `.eprj3`
- 当前阶段：**P1 模型规划 → 选型 → 查手册 → 逻辑原理图**

## 为什么叫“飞线计划”

“飞线”在硬件里是把断开的点连起来；在这里也是把需求、模块、文档和验证流程连成一条可执行路径。它既指模块之间的连接，也保留硬件调试时 0Ω/飞线的真实含义。

## P1 WebUI

![BoardBlocks · data-driven JLCEDA Pro schematic](docs/images/p1-eda-engineer-p1.png)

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
- **真实嘉立创 EDA 专业版原理图**：`eda_schematic.svg` + `eda_schematic_p2.svg` + `eda_erc.json` + `eda_manifest.json`
  - 数据驱动：只读取 `design.components` / `design.nets`，无固定 ref、固定型号、固定坐标表；匹配失败进入 `missing`，不做错误替换
  - 真实 EDA 专业版校验：`JLCEDA Pro 4.1.126`，`endpoint=JLCEDAPro...`；标准版会被拒绝
  - 半离线/在线库下：29 个 BOM 器件中 28 个放置；`U1 AT89C51-24PU` 不自动替换，选型阶段给出 `AT89C51RC-24PU`（C613530）候选，等待用户确认或上传
  - 2 页、8 个分块、38 个网络标签、1 条本地短线、29 个电源/地标志
  - 分块：MCU/CLOCK/RESET、POWER、RTC/CLOCK、OUTPUT、DISPLAY、TEST POINTS、INPUT、INTERFACE/DEBUG
  - 验证：分块框重叠 0、器件重叠 0、裁切 0、重复共线段 0；真实 ERC 19 条 warning（0 error/fatal）
  - 复杂/跨块网络用真实**网络标签**（`SCH_PrimitiveAttribute.createNetLabel`），块内两引脚网络尝试短线
  - EDA 工作模式检测：`sys_Environment`；检测到全离线时 WebUI 顶部显示橙色提示，要求切换半离线/在线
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

现在已有一张**真实由嘉立创 EDA 专业版生成并导出的两页原理图**：29 个 BOM 器件中放置 28 个；当前 EDA 为半离线模式，在线库可检索到 `AT89C51RC-24PU`（C613530），但系统不会在未确认时自动替换 MCU。2 页、8 个分块、38 个网络标签、1 条块内短线、29 个电源/地标志。

它仍不是可直接投产的完整原理图：密集引脚处的网络标签还有文字重叠；块内直连目前只成功 1 条，其余因碰撞规划回退到标签；ERC 有真实 warning，没有 error/fatal；MCU 替代确认/上传 UI、手工编辑和完整 ERC/DRC/Gerber 是下一阶段。

库核对目前是**警告 + 询问**：缺料会显示候选/缺失并提示用户，但不会强行阻断流程。下一步把它升级为必须确认的阻塞门，并支持在 WebUI 里选择替代料或上传封装/引脚定义。

## 设计文档

- [系统设计方案](docs/design.md)

## 和 FirstLight 的关系

同目录下的 `FirstLight` 是上一轮技术验证原型，仅保留为 EDA CLI / 网表解析的参考，不属于本项目运行时，也不会混入 BoardBlocks 的品牌与仓库结构。BoardBlocks 以本目录为根。
