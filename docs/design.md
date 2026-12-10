# BoardBlocks 飞线计划 · 系统设计方案

> 版本：0.1（设计评审稿）  
> 日期：2026-12-10  
> 状态：设计阶段，尚未实现  
> 读者：产品、前端、后端、EDA 适配、Agent/模型、测试  
> 范围：开发板设计；架构上支持未来扩展到 DCDC、整机、3D 外壳等

---

## 0. 摘要

**BoardBlocks 飞线计划**是一个独立运行的模块化开发板设计 Agent。用户用自然语言或结构化表单描述需求，系统按阶段完成：

```text
需求 → 主控/IO → 电源 → 原理图 → PCB → DRC → 制造包 → 上电测试
```

每个阶段都有结构化产物、可视化验收门、证据和回滚点。系统不是一个“许愿画板”，而是一套可以反复使用、组合、替换的硬件设计工作流。

核心设计选择：

1. **独立运行时**：交付物是本地 Agent + WebUI，不依赖 DSH 或其他 Agent 宿主；用户自备模型 API Key。
2. **乐高式模块**：基础块 → 阶段 → 流程 → 领域包，可递归组合。
3. **MCU 用 Adapter，不建大数据库**：按需解析 datasheet / 引脚 / 封装 / 最小系统；缺资料就停，不硬生成。
4. **产物驱动上下文**：阶段之间传 JSON/Markdown/`.eprj3`，不靠聊天历史续命。
5. **阶段门**：ERC/DRC/证据/人工确认缺一不可；模型不能跳阶段。
6. **开发板优先**：先把开发板流程打通；未来用同一套模块系统组装 DCDC 或其他硬件流程。

---

## 1. 产品定位

### 1.1 一句话

> 把开发板拆成积木，再拼成你的板。

### 1.2 目标用户

| 用户 | 需求 | 系统提供 |
|---|---|---|
| 新手/学生/创客 | 想把“带 I2C 屏幕、蜂鸣器、LED 的板”变成可制造工程 | 问答式需求、推荐选型、功能块、可视化验收 |
| 硬件工程师 | 想复用成熟块、控制引脚/电源/板框、快速改版 | 专业模式、显式约束、阶段门、diff/回滚 |
| 小团队/课程 | 想标准化开发板流程、交接和复用 | 模块 SDK、项目模板、产物/证据、版本管理 |
| 未来的其他领域 | DCDC、整机、外壳、仿真 | 同一模块系统组装新的领域包 |

### 1.3 设计原则

1. **模块化**：任何能力都应能被组合、替换、复用。
2. **产物优先**：阶段之间以 artifact 为契约，不以聊天记录为状态。
3. **验证优先**：模型可以建议，但不能绕过 ERC/DRC/几何/引脚校验。
4. **异常优先**：资料不全、封装不符、需求矛盾时，系统停下来解释，不猜。
5. **本地优先**：项目文件、Key、EDA 操作都在本机；只有模型 API 调用出网。
6. **审美**：WebUI 是工作台，不是聊天框；每个阶段有清晰的视觉产物。
7. **可扩展**：新增 MCU、功能块、领域包，不改核心引擎。

### 1.4 当前范围

- 开发板：MCU/模组 + 电源 + USB/下载 + IO + 测试点 + 板框。
- 原理图、PCB、ERC/DRC、Gerber/钻孔/PnP/BOM/STEP。
- 新手/专业模式、阶段门、变更管理、上电测试计划、故障诊断。
- 3 个可运行案例：正常、需求变更、MCU 资料缺失/故障。

### 1.5 第一版聚焦

第一版先把**开发板设计闭环**做扎实：需求、主控、IO、电源、原理图、PCB、制造包、上电测试。未验证的能力不写进验收承诺；模块系统会为后续扩展保留接口。

---

## 2. 总体架构

### 2.1 架构图

```mermaid
flowchart TB
  UI["WebUI<br/>React + Vite"] --> API["Local API<br/>FastAPI"]
  API --> ORCH["Orchestrator<br/>状态机 / 阶段门 / 回滚"]
  ORCH --> STAGES["Stage Modules<br/>intake / mcu / io / power / sch / pcb / fab / bringup"]
  STAGES --> AGENTS["Agent Runtime<br/>Planner / Executor / Critic"]
  STAGES --> TOOLS["Tool Registry<br/>EDA / datasheet / geometry / manufacturing"]
  AGENTS --> MODELS["Model Provider Adapter<br/>DeepSeek / OpenAI-compatible"]
  TOOLS --> EDA["嘉立创 EDA 专业版 CLI<br/>lceda-pro"]
  ORCH --> ART["Artifact Store<br/>project.json / JSON / .eprj3 / images"]
  ART --> UI
```

### 2.2 运行时边界

```text
开发期（不进入交付物）:
  DSH / 其他编码 Agent  → 辅助写代码、测试、文档

运行期（交付物）:
  BoardBlocks 本地服务  → 用户浏览器
  ├─ 模型 API（用户 Key）
  ├─ 嘉立创 EDA CLI
  └─ 本地项目目录
```

- **不依赖 DSH**：交付物不 import DSH，不要求用户安装 DSH。
- **模型可配置**：DeepSeek 原生适配 + OpenAI-compatible 通用适配；用户填 Key。
- **EDA 是外部依赖**：启动时 `doctor` 检查；缺客户端只提示，不擅自安装。

### 2.3 技术栈建议

| 层 | 建议 | 原因 |
|---|---|---|
| 后端 | Python 3.12 + FastAPI | EDA/数据处理/LLM 生态成熟 |
| 前端 | React + TypeScript + Vite | 阶段工作台、可视化、组件化 |
| 状态 | 文件系统 + SQLite（可选） | 项目可读、可 Git、可迁移 |
| 任务 | 本地进程 + SSE/WebSocket | 一行命令启动，无需外部服务 |
| 打包 | `pipx` / `uvx` / 单文件启动器 | `boardblocks web` 即可 |
| 测试 | pytest + Playwright | 后端/前端/端到端 |

---

## 3. 模块系统：乐高式递归组合

### 3.1 Module 契约

每个模块有一个 `module.json`：

```json
{
  "id": "schematic.generate",
  "version": "0.1.0",
  "kind": "stage",
  "title": "生成原理图",
  "inputs": ["io_map.json", "power_tree.json", "mcu_model.json", "bom.json"],
  "outputs": ["project.eprj3", "erc.json", "schematic.png"],
  "requires": ["eda.lceda", "model.provider", "schemas"],
  "gate": ["schema", "erc", "critic", "user"],
  "modes": ["beginner", "pro"],
  "permissions": ["eda.write", "filesystem.project"]
}
```

`kind`：

| kind | 含义 | 例子 |
|---|---|---|
| `primitive` | 原子工具 | 搜索库、读网表、算分压、跑 DRC、导出 Gerber |
| `stage` | 一个阶段 | 原理图生成、PCB 生成、制造包 |
| `flow` | 阶段组成的 DAG | 开发板流程、DCDC 流程 |
| `domain-pack` | 某个领域的完整包 | `devboard`、`dcdc` |
| `adapter` | 外部系统适配 | `eda.lceda`、`model.deepseek`、未来的 `blender` |
| `ui` | 模块自带界面 | 引脚分配器、板框编辑器、BOM 审核 |

### 3.2 递归组合

```mermaid
flowchart LR
  P["primitive<br/>搜库/读网表/DRC"] --> S["stage<br/>schematic"]
  S --> F["flow<br/>devboard"]
  F --> D["domain-pack<br/>devboard-pack"]
  D --> BIG["更大的 flow<br/>整机/课程/产品"]
  F --> F2["另一个 flow<br/>dcdc"]
  F2 --> D2["dcdc-pack"]
```

规则：

- 一个 `flow` 可以整体作为另一个 `flow` 的模块。
- 模块边界只暴露 schema，不暴露内部实现。
- 新增领域 = 新增 `domain-pack`，复用已有 primitive/stage。
- 新增 MCU = 新增 `adapter`，不改核心。
- 新增功能块 = 新增 `block`，不改流程。

### 3.3 注册、版本与依赖

- 本地注册表：`modules/` + `packs/` + 项目级 `custom/`。
- 版本：semver；`lock.json` 锁定模块版本。
- 依赖：`requires` 声明；启动时解析，缺依赖则阻止运行。
- 权限：模块声明所需权限；用户安装时确认。
- 回滚：每个阶段产物不可变；新版本追加，旧版本保留。

### 3.4 示例：开发板流程

```text
devboard.flow
├─ intake
├─ mcu.select
├─ io.inventory
├─ power.plan
├─ schematic.flow
│  ├─ place.minimum_system
│  ├─ place.blocks
│  ├─ wire.nets
│  └─ erc.check
├─ pcb.flow
│  ├─ outline
│  ├─ place
│  ├─ route
│  └─ drc.check
├─ fab.export
└─ bringup.plan
```

未来 `dcdc.flow` 可以复用 `power.plan`、`pcb.flow`、`fab.export`，只替换拓扑/选型/布局模板。

---

## 4. 阶段流水线

### 4.1 Stage 契约

```json
{
  "id": "pcb",
  "version": "0.1.0",
  "inputs": ["schematic.eprj3", "board_spec.json", "drc_rules.json"],
  "outputs": ["pcb.eprj3", "drc.json", "stackup.json", "pcb.png"],
  "gate": ["schema", "drc", "connectivity", "critic", "user"],
  "next": ["fab", "change"]
}
```

### 4.2 阶段表

| # | 阶段 | 输入 | 产物 | 门 |
|---|---|---|---|---|
| 0 | Intake | 自然语言/表单 | `requirements.json`、`board_spec.json` | 需求/板框确认 |
| 1 | MCU Select | 需求、偏好 | `mcu_choice.json`、`mcu_model.json` | MCU Ready |
| 2 | IO Inventory | 用户设备描述 | `io_map.json`、`pin_plan.json`、电源预算 | 引脚/电压/电流确认 |
| 3 | Power Plan | IO/MCU | `power_tree.json`、保护/去耦/限流 | 电源预算通过 |
| 4 | Sourcing | 架构/IO/电源 | `bom.csv`、`selection.json`、`datasheet_facts.json`、`library_check.json` | 选型证据 + 嘉立创库核对 + NEEDS_REVIEW |
| 5 | Schematic | 选型/netlist | `schematic.netlist.json`、`schematic.svg`、`schematic_checks.json` | 逻辑检查 + 用户 |
| 6 | PCB | 原理图/板框 | `.eprj3`、`drc.json`、叠层、截图 | DRC + 连通性 + 用户 |
| 7 | Fabrication | PCB | Gerber、钻孔、PnP、BOM、STEP | 制造包检查 |
| 8 | Bring-up | 设计 | `test_plan.json`、`fault_tree.json` | 测试计划确认 |
| 9 | Change | 变更请求 | 影响分析、diff、新版本 | 用户确认 |

> P1 实际执行到 **Schematic** 结束：生成逻辑 netlist 和可读网络视图；EDA `.eprj3` 写入、ERC/DRC 是下一阶段。  
> Sourcing 会调用 `lceda-pro` 系统库做 `library_check`：精确命中 / 替代候选 / 缺失。查询会做多关键词与功能归一化（例如 `LCD1602A` 可匹配 `LCM1602K-NSW-BBW` 模块），避免只因名称不同误判缺失。缺失时提示用户改选或上传封装/引脚定义；当前为警告门，下一版升级为阻塞门。

### 4.3 阶段门

每个门由四层组成：

1. **Schema**：产物结构合法。
2. **Tool**：ERC/DRC/网表一致/连通性/制造包可导出。
3. **Critic**：独立复核，不接受执行 Agent 的自证。
4. **User**：可视化确认/驳回/修改。

任何一层失败 → 阶段 `blocked`，保留现场，不自动进入下一阶段。

### 4.4 新手/专业模式

| 维度 | 新手 | 专业 |
|---|---|---|
| 入口 | 自然语言、卡片、推荐 | 表单、JSON、显式约束 |
| MCU | 推荐 2–3 个，默认第一个 | 自选型号/封装/引脚 |
| IO | 逐项问“接什么、几伏、几安” | 表格/批量导入 |
| 板框 | 预设尺寸 + 圆角/孔/槽模板 | DSL/几何编辑 |
| 确认 | 关键节点确认 | 每阶段确认 |
| 错误 | 用图解释 + 推荐 | 证据 + 详细日志 |

两者共用同一个阶段引擎，区别是问题深度、默认值、确认频率。

### 4.5 状态机

```text
draft → running → awaiting_user → approved
                   ↘ blocked ↗
                   ↘ failed → retry/rollback
approved → superseded (change)
```

`project.json` 是唯一状态源。

---

## 5. MCU Adapter：通用，但不建大数据库

> **不维护“支持的主控白名单”**。模型可以提出任意主控；Adapter 只负责拿资料、校验以及返回 `MCU_NOT_READY`。白名单会把 Agent 退化成预设选择器，和产品目标冲突。

### 5.1 契约

```text
MCUAdapter:
  resolve(part)              -> MCUModel | NOT_FOUND
  datasheet(part)            -> DocRef | MISSING
  pinmap(part)               -> PinMap | MISSING
  minimumSystem(part)        -> Template | MISSING
  footprint(part)            -> FootprintRef | MISSING
  validate(model)            -> READY | MISSING | CONFLICT
```

### 5.2 MCUModel

```json
{
  "identity": {
    "vendor": "Espressif",
    "family": "ESP32-S3",
    "part": "ESP32-S3-WROOM-1-N8R8",
    "package": "module",
    "pinCount": 41
  },
  "power": {"rails": ["3V3"], "current": "..."},
  "pins": [
    {
      "number": "4",
      "name": "IO4",
      "functions": ["GPIO4", "..."],
      "voltage": "3.3V",
      "resetState": "...",
      "bootStrap": false
    }
  ],
  "minimumSystem": {
    "decoupling": "...",
    "reset": "...",
    "boot": "...",
    "clock": "...",
    "debug": "..."
  },
  "library": {
    "lcsc": "C2913201",
    "symbolUuid": "...",
    "footprintUuid": "...",
    "padMap": {"1": "GND", "2": "3V3"}
  },
  "docs": [{"url": "...", "revision": "...", "pages": ["1-10"]}],
  "evidence": ["pin table", "package drawing", "reference design"]
}
```

### 5.3 Provider（按需，不预装全量）

- `LocalCacheProvider`：已解析过的 MCU。
- `JlcLibraryProvider`：嘉立创 EDA 系统库/个人库/工程库。
- `DatasheetProvider`：子代理解析 PDF，产出 pinmap/minimum system。
- `UserUploadProvider`：用户上传 datasheet / 封装 / 最小系统。
- `VendorPackProvider`：未来接厂商/社区包。

流程：

```text
resolve(part)
  → 查本地缓存
  → 查 EDA 库
  → 查 datasheet / 用户上传
  → 仍缺失 => MCU_NOT_READY
```

### 5.4 MCU_NOT_READY

```json
{
  "code": "MCU_NOT_READY",
  "part": "STM32H743VIT6",
  "missing": ["footprint pad map", "BOOT0 strap"],
  "options": [
    "改用已支持的 STM32H743VGT6（同系列，封装不同）",
    "上传 datasheet + 封装 + 最小系统",
    "只生成到原理图，PCB 由用户补全"
  ]
}
```

原则：

- 不生成不确定的封装/引脚。
- 不把“模型觉得对”当成 ready。
- 用户上传后，仍要通过 pin/pad/网表校验。

---

## 6. Block SDK：功能块

### 6.1 Block Manifest

```json
{
  "id": "io.i2c_header",
  "version": "0.1.0",
  "category": "interface",
  "params": {
    "voltage": ["3.3V", "5V"],
    "pins": ["VCC", "GND", "SCL", "SDA"],
    "pullup": "optional"
  },
  "provides": ["i2c.bus"],
  "requires": ["power.rail"],
  "schematic": "templates/i2c_header.sch.json",
  "layout": "templates/i2c_header.pcb.json",
  "tests": ["pullup", "voltage", "address"],
  "faultTree": "faults/i2c.md"
}
```

### 6.2 初始块（实现阶段再填充）

- 电源：USB-C 输入、DC 输入、LDO、Buck、保护、去耦。
- 主控：ESP32-S3 / STM32F103 最小系统（由 MCU Adapter 提供）。
- 接口：I2C、SPI、UART、CAN、USB、RS485、GPIO header。
- 人机：LED、按键、蜂鸣器、RGB、OLED 接口。
- 采样：ADC 分压、运放、基准。
- 调试：测试点、0Ω 跳线、SWD/UART 排针。
- 结构：安装孔、开槽、板边连接器。

### 6.3 组合规则

- 电压域匹配（3.3V/5V/1.8V）。
- 引脚复用冲突。
- 电流预算/去耦。
- 总线地址/终端/上拉。
- 测试点覆盖。
- 板框/连接器/安装孔避让。

### 6.4 自定义功能

用户提出“加一个蜂鸣器，低电平触发，GPIO4 控制”：

1. 匹配 `output.buzzer` 块；
2. 生成参数：电压、驱动方式、GPIO、限流；
3. 加原理图/布局/测试点/0Ω；
4. Critic 检查；
5. 用户确认；
6. 可保存为项目级自定义块，未来复用。

没有匹配块时，Agent 可以提出“新块草案”，但必须经过用户确认和验证，不直接进入正式库。

---

## 7. 需求与板框 DSL

### 7.1 需求采集

新手模式用卡片/问答，专业模式用表单/JSON。统一落成：

```json
{
  "name": "桌面环境监测板",
  "useCase": "OLED 显示温湿度，按键切换页面，蜂鸣器报警",
  "mcuPreference": "ESP32-S3",
  "power": {"source": "USB-C", "voltage": "5V", "battery": false},
  "io": [
    {"device": "I2C OLED", "voltage": "3.3V", "interface": "I2C", "address": "0x3C"},
    {"device": "蜂鸣器", "voltage": "3.3V", "interface": "GPIO", "drive": "low-side"}
  ],
  "board": {"width": 50, "height": 50, "unit": "mm", "layers": 2},
  "assembly": "SMT",
  "debug": ["USB", "UART", "SWD"],
  "testability": ["3.3V TP", "GND TP", "I2C TP"]
}
```

### 7.2 板框 DSL

```json
{
  "shape": "rounded_rect",
  "width": 50,
  "height": 50,
  "cornerRadius": 4,
  "holes": [
    {"x": 3, "y": 3, "d": 3.2, "plated": false},
    {"x": 47, "y": 3, "d": 3.2, "plated": false}
  ],
  "slots": [
    {"x": 20, "y": 2, "w": 10, "h": 3, "r": 1.5}
  ],
  "keepouts": [
    {"x": 0, "y": 0, "w": 8, "h": 8, "reason": "USB-C 插头"}
  ]
}
```

编译到 EDA：

- 板框 → layer 11 的 `Region`；
- 孔 → Pad/Via 的 hole 属性；
- 槽 → Region/Board Outline 几何；
- 连接器/安装孔 → 器件 + 禁布区。

校验：

- 自交/闭合；
- 孔到边、槽到边、孔到孔；
- 连接器插拔空间；
- 安装孔与器件避让；
- 板框与铜皮/丝印边界。

> 自然语言可以生成 DSL，但不能直接生成未经校验的坐标。

---

## 8. EDA 接入

### 8.1 适配器接口

```text
LcedaAdapter:
  doctor() -> version/mode
  open(project, headless) -> session
  close(session)
  list_boards(session)
  export_netlist(board) -> JSON
  export_bom(board) -> CSV
  search_library(query) -> items
  get_datasheet(part) -> URL
  run_erc(page) -> violations
  run_drc(board) -> result
  create_schematic(...)
  create_pcb(...)
  set_outline(...)
  place(...)
  route(...)
  export_fab(...)
  screenshot(...)
```

### 8.2 读

已探测/可用：

- 原生 JSON 网表：`components[]`、`pinInfoMap`、`props`、`net`；
- BOM：MPN/LCSC/封装/数量；
- 库搜索：名称、分类、Symbol/Footprint/3D、`otherProperty`（含 Datasheet URL）；
- DRC：原理图 violation 数组；PCB `checkDetailed`（state/totalCount/violations/position/ruleName/errorType/obj1/obj2/explanation）；
- 规则配置：`JLCPCB Capability(...)`，含 Spacing/Physics/Plane/Expansion/Copper/Drill/Silkscreen/SolderMask；
- 板框：layer 11 的 Region；孔：Pad/Via hole 属性；叠层：`getStackup`；
- 制造：Gerber、PnP、BOM、STEP；另有钻孔/IPC/ODB/DXF/PDF 等接口。

### 8.3 写

- 原理图：`SCH_Source*` API（器件/导线/网络标签/端口）；
- PCB：`PCB_Document` 命令组 + `PCB_Primitive*`；`autoRouting/autoLayout` 作为辅助；
- 所有写入在**项目副本**上执行；阶段门通过后才替换正式工程；
- 批量写入 + 命令组 + undo/rollback；保存前校验。

### 8.4 已知边界与降级

- PCB 源级 API 不如原理图公开：第一版以“模板布局 + 规则约束 + autorouter + 后验检查”为主，不承诺任意板全自动布线。
- 库不是全量：离线系统库只覆盖一部分；缺失时提示用户上传/换料/在线模式。
- 制造检查：第一版以 DRC + 网表一致 + 连通性 + 制造包可导出为主。
- 封装/引脚：只允许库对象；禁止模型自由生成 footprint。
- 自动布线质量：v1 只保证 DRC/连通性；信号质量/热/EMC 后续。

---

### 8.5 P1 真实 EDA 原理图草稿

当前已跑通的垂直切片：

1. 复制 fixture `.eprj3` 到 `data/eda_designs/<project_id>`；
2. `lceda-pro open --headless`；
3. `dmt_Schematic.createSchematic()` 创建原理图页；
4. 按模型 BOM 查嘉立创库，优先选 DIP-40 8051 / DS1302 / 1602 模块；
5. `sch_PrimitiveComponent.create()` 放置库器件；
6. 在电源/地引脚上创建 Power/Ground 标记；
7. `sch_PrimitiveWire.create()` 连 RTC 三线和 LCD 的关键线；
8. `sch_Document.save()`；
9. `sch_ManufactureData.getSvgFile()` 导出真实 EDA SVG；
10. `sch_Drc.check()` 返回真实 ERC。

产物：`eda_schematic.svg`、`eda_erc.json`、`eda_manifest.json`。

**边界**：当前是 3 个核心器件的草稿，不是完整全板原理图；替代料需要用户确认，完整连线、手工编辑和 Gerber 仍未完成。

## 9. 模型 Provider

### 9.1 接口

```text
ModelProvider:
  health() -> ok/latency
  chat(messages, tools, schema) -> text/toolCalls
  stream(...)
  usage() -> tokens/cost
```

### 9.2 Provider

- `deepseek`：原生 API。
- `openai-compatible`：`base_url` + `api_key` + `model`，覆盖大多数厂商/本地服务。
- `mock`：测试用，固定响应。
- 未来：专用适配（OpenAI/Claude/Gemini）按需增加。

### 9.3 Key 管理

- 存储位置：`%LOCALAPPDATA%\BoardBlocks\settings.json`（Windows；与安装目录分离，升级不清除）。
- 加密：Windows DPAPI（`CryptProtectData` / `CryptUnprotectData`），绑定当前 Windows 用户；文件权限 600。
- 非 Windows 开发回退：`file-0600`，UI 明确标注“非加密回退”，不冒充 DPAPI。
- 只存密文；API 只返回 `has_key`、`storage`、`persisted`，不返回 Key。
- 永不写入日志、项目产物、Git。
- 每次运行记录 provider/model/version/usage，不记录 Key。
- 参考原则：DSH 把凭证放在用户目录 `~/.dsh/.credentials.yaml`，与安装目录分离；BoardBlocks 同样把配置放在用户目录，并额外使用 OS 级加密。

### 9.4 模型分工

| 角色 | 用模型做什么 | 不做什么 |
|---|---|---|
| Intake | 需求澄清、追问 | 不选最终封装 |
| Librarian | datasheet 抽取/摘要 | 不生成 pin/pad |
| Architect | 方案/电源/IO 建议 | 不算具体数值 |
| Schematic | 块选择/网络命名 | 不手写坐标 |
| PCB | 布局/布线策略 | 不做 DRC 判定 |
| Critic | 独立复核/找反例 | 不修改产物 |
| Bring-up | 故障假设/下一步测量 | 不伪造读数 |

---

## 10. Agent 协作与上下文

### 10.1 角色

```text
Orchestrator（代码，不是模型）
  ├─ Planning Agent（需求 → MCU/IO/电源/BOM/netlist）
  ├─ Intake Agent
  ├─ Librarian Agent
  ├─ Architect Agent
  ├─ Schematic Agent
  ├─ PCB Agent
  ├─ Critic Agent（sourcing/schematic 独立 review）
  └─ Bring-up Agent
```

Orchestrator 控制阶段与门；Agent 不能跳阶段，不能自己批准自己。

### 10.2 Context Pack

每个阶段只拿：

- 上游 artifacts（按 ID）；
- 相关 MCU/Block 片段；
- 相关 datasheet 页；
- 规则/schema；
- 用户本轮输入。

不拿：整段聊天、整块工程、全部 datasheet。

### 10.3 产物即记忆

```text
project.json
artifacts/
  requirements.v1.json
  board_spec.v1.json
  mcu_model.v1.json
  io_map.v1.json
  power_tree.v1.json
  schematic.v1.eprj3
  erc.v1.json
  pcb.v1.eprj3
  drc.v1.json
  fab.v1/
  test_plan.v1.json
decisions.md
```

UI 的“摘要”是给人看的；机器只读 artifacts。

### 10.4 变更

```text
change_request.json
  → 影响图（哪些 block/pin/rail/PCB/测试点）
  → 只重跑受影响阶段
  → 新版本 + diff
  → 用户确认
```

旧版本永久保留；支持回滚。

---

## 11. WebUI

### 11.1 启动

```powershell
boardblocks web
# BoardBlocks running at http://127.0.0.1:8765
```

首次启动：

1. Doctor：Python/EDA/模型连通性；
2. 选择/输入模型 Provider、API Key；
3. 新建项目或打开最近项目；
4. 选择新手/专业模式。

### 11.2 布局

```text
┌──────────────────────────────────────────────────────────┐
│ 项目名 / 模式 / 模型 / 健康状态 / 运行/停止               │
├──────────────┬───────────────────────────┬───────────────┤
│ 阶段轨       │ 中央工作区                 │ 产物 inspector │
│ 0 需求       │ 对话 / 表单 / 板框编辑      │ 原理图预览     │
│ 1 主控       │ 当前问题 / 推荐 / 证据      │ PCB 预览       │
│ 2 IO         │                           │ 电源树         │
│ 3 电源       │                           │ BOM / DRC      │
│ 4 原理图     │                           │ 测试点         │
│ 5 PCB        │                           │ 证据/日志      │
│ 6 制造       │                           │               │
│ 7 测试       │                           │               │
├──────────────┴───────────────────────────┴───────────────┤
│ 时间线 / 版本 / 变更 / 回滚                               │
└──────────────────────────────────────────────────────────┘
```

### 11.3 视觉语言

- 工作台，不是聊天框：石墨黑/暖铜/青色，细微网格，硬件感。
- 数字/引脚用等宽字体；状态用颜色 + 文案，不只靠颜色。
- 新手模式：大卡片、一步一屏、推荐理由；专业模式：密集表格、可编辑。
- 阶段完成时给“验收卡”：产物缩略图 + 检查项 + 通过/驳回/修改。
- 错误状态：说明发生了什么、影响什么、下一步选项；不弹红墙。

### 11.4 关键页面

1. 新建项目：一句话/表单/模板。
2. 需求确认：板框预览 + 接口清单 + 电源。
3. 主控选择：推荐卡 + datasheet 摘要 + 风险。
4. IO 规划：引脚表 + 冲突高亮 + 电源预算。
5. 原理图验收：截图/缩放 + ERC + 证据。
6. PCB 验收：2D/3D 预览 + DRC + 测试点。
7. 制造包：Gerber/BOM/PnP/STEP 下载。
8. 上电测试：测试点表 + 输入读数 + 诊断树。
9. 变更：diff + 影响范围 + 重跑。
10. 运行状态条：模型 / 推理档位 / 轮次 / 步骤 / tok/s / token / 缓存命中 / 上下文估算；“本轮权限” popover 展示项目读写、EDA 探测/写入、模型 API、网络、安装与下载边界。

---

## 12. 数据与产物

### 12.1 `project.json`

```json
{
  "id": "prj_...",
  "name": "桌面环境监测板",
  "mode": "beginner",
  "createdAt": "...",
  "stage": "schematic",
  "status": "awaiting_user",
  "provider": {"id": "deepseek", "model": "..."},
  "artifacts": {
    "requirements": {"version": 1, "hash": "...", "path": "..."},
    "board_spec": {"version": 1, "hash": "...", "path": "..."}
  },
  "approvals": [],
  "history": []
}
```

### 12.2 关键 schema

| 文件 | 内容 |
|---|---|
| `requirements.json` | 用途、电源、IO、环境、成本、调试 |
| `board_spec.json` | 尺寸、形状、孔、槽、层数、安装 |
| `mcu_model.json` | 主控、引脚、封装、最小系统、证据 |
| `io_map.json` | 设备、接口、引脚、电压、电流 |
| `power_tree.json` | 轨、稳压器、保护、去耦、预算 |
| `bom.json` | C 号、MPN、封装、数量、替代 |
| `erc.json` / `drc.json` | 违规、位置、对象、规则 |
| `test_plan.json` | 测试点、预期、限流、顺序 |
| `fault_tree.json` | 现象→测量→假设→动作 |
| `change_request.json` | 变更、影响、重跑阶段 |

所有 artifact 带：`id / version / hash / producer / evidence / status`。

---

## 13. 异常与恢复

| 错误 | 行为 | 恢复 |
|---|---|---|
| 需求歧义 | 追问，不猜 | 用户选择/补充 |
| `MCU_NOT_READY` | 停止生成，列缺失项 | 换主控/上传资料 |
| 库无器件 | 推荐替代/让用户上传 | 重新解析 |
| 封装/引脚冲突 | 阻止，展示对照 | 修库/换封装 |
| ERC 失败 | 停在原理图 | 修复/豁免（需理由） |
| DRC 失败 | 停在 PCB | 修复/调整规则 |
| 自动布线失败 | 保留布局，降级手工/模板 | 用户确认 |
| 模型超时/限流 | 重试/切换 Provider | 继续 |
| 几何非法 | 阻止写 EDA | 修 DSL |
| 用户驳回 | 回滚到上一版 | 修改 |

原则：**不静默降级，不覆盖旧版本，不把失败藏起来。**

---

## 14. 验收与案例

### 14.1 三个案例

**C1 正常开发板**

- 需求：ESP32-S3 + I2C OLED + 蜂鸣器 + LED + 2 按键，USB-C 5V，50×50，2 层，4 个 M3 孔，1 个槽。
- 期望：需求/板框 → 主控 → IO/电源 → 原理图 ERC → PCB DRC → Gerber/STEP → 测试计划。
- 判据：ERC/DRC 通过、网表一致、BOM 可采购、测试点覆盖、制造包可导出。

**C2 需求变更**

- 变更：加 1.8V 轨 / 换 I2C 屏幕 / 加一个开槽。
- 期望：影响分析 → 只重跑受影响阶段 → diff → 新版本。
- 判据：旧版本保留、变更范围正确、未受影响阶段不重跑。

**C3 MCU 资料缺失/故障**

- 场景 A：选了一个缺 datasheet/封装的 MCU → `MCU_NOT_READY`，推荐替代/上传，不生成。
- 场景 B：上电 3.3V 只有 0.8V → 给出 TP 测量顺序、预期值、0Ω/飞线排查建议。
- 判据：不猜、不伪造、测量步骤可执行。

### 14.2 指标

- 阶段完成率 / 门通过率；
- ERC/DRC 违规数；
- 网表一致率；
- BOM 可得率；
- 测试点覆盖率；
- 变更影响范围准确率；
- 人工干预次数；
- 端到端时间；
- `MCU_NOT_READY` 处理正确率。

### 14.3 测试层次

- 单元：schema、电源计算、引脚冲突、几何校验。
- 契约：每个 module 的输入/输出。
- Golden：已知工程的产物对比。
- E2E：WebUI 从需求到制造包。
- 异常：缺资料、DRC 失败、模型超时。
- 未来：真实板卡上电/测量。

---

## 15. 开发阶段

> 不设截止日期，按可验收的里程碑推进。

### P0 基础与 spike

- Provider adapter（DeepSeek + OpenAI-compatible）。
- WebUI 壳 + 项目状态 + artifact store。
- EDA adapter：打开/导出/库/DRC/截图。
- 一个 MCU adapter（实现阶段选定）。
- 一个 block（例如 I2C header）。
- **Go/No-Go**：创建 `.eprj3`、板框/孔/槽、原理图、PCB、DRC、Gerber。

### P1 垂直切片

- 一个开发板从需求到制造包。
- 新手模式最小闭环。
- 阶段门/验收卡。
- C1 正常案例。

### P2 模块化

- Module SDK / 注册表 / 版本/权限。
- Block 库（5–8 个）。
- 第二个 MCU adapter。
- 专业模式。
- C2 变更案例。

### P3 测试与故障

- 测试点/0Ω 规划。
- 上电测试计划。
- 故障树/测量协议。
- C3 异常案例。

### P4 硬化

- 3 个案例回归。
- WebUI 视觉/交互打磨。
- 打包/安装/doctor。
- 文档/演示/评测。

### P5 扩展

- DCDC pack。
- ngspice / 3D / Blender / SolidWorks / Proteus 模块。
- 更多 MCU/Block/社区库。

---

## 16. 仓库结构

```text
boardblocks/
├── apps/web/                 # React + Vite
├── services/api/             # FastAPI
├── core/                     # 状态机 / 模块引擎 / artifact / gate
├── modules/                  # 内置 primitive/stage/flow
├── packs/devboard/           # MCU packs / blocks / rules / templates
├── adapters/eda/             # lceda-pro
├── adapters/models/          # DeepSeek / OpenAI-compatible
├── sdk/python/               # Module SDK
├── schemas/                  # JSON Schema
├── tests/                    # unit / contract / e2e / golden
└── docs/                     # 设计/决策/案例
```

---

## 17. 风险与降级

| 风险 | 影响 | 降级 |
|---|---|---|
| PCB 源级写入/自动布线不稳定 | 无法全自动出板 | 模板布局 + autorouter + 人工确认 |
| MCU/封装库不全 | 无法生成 | `MCU_NOT_READY` + 上传/换料 |
| datasheet 解析错 | 引脚错 | 证据/页码 + 三方校验 + 人工确认 |
| 自动布线质量 | 板可做但不好 | v1 只承诺 DRC/连通性；质量后验 |
| 模型成本/延迟 | 体验差 | 上下文切片 + 缓存 + Provider 切换 |
| WebUI 范围膨胀 | 延期 | 阶段工作台优先，不做通用画布 |
| Key 安全 | 泄露 | 本地/掩码/不写日志 |

---

## 18. 待定决策

1. 第一个 MCU Adapter：ESP32-S3 还是 STM32F103？
2. 第一版 Provider：DeepSeek + OpenAI-compatible，还是只做 DeepSeek？
3. Key 存储：已决定使用 Windows DPAPI + 用户目录（`%LOCALAPPDATA%\BoardBlocks`）；非 Windows 仅开发回退。
4. 模块分发：本地目录优先，还是做 registry？
5. WebUI：React 前端 + FastAPI，还是先服务端渲染？

建议默认：ESP32-S3、DeepSeek + OpenAI-compatible、Windows DPAPI、本地模块目录、React + FastAPI。

---

## 19. 设计结论

BoardBlocks 的核心不是“生成”，而是**可组合的工程流水线**：

- 模块可递归复用；
- MCU 通过 Adapter 按需接入；
- 阶段有产物、门、证据、回滚；
- WebUI 让新手能看懂、专业人能控制；
- 运行时独立，模型可换；
- 开发板是第一辆车，不是终点。

这份文档作为实现基线；后续每个模块的详细 schema、API、UI 和测试，在对应设计子文档中展开。
