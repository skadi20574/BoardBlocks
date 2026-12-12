# Changelog

## 0.1.0-alpha.2 — 2026-12-13

### Added / Fixed

- 数据驱动 JLCEDA Pro 原理图生成器收口：
  - 三套样本全部 PASS：AT89C51RC、STM32F103、RP2040+LCD；
  - 29/29、22/22、16/16 放置；
  - 每页 frame/title 全通过，标题字体 11，所有标题在框内；
  - 网络标签 0 贴脚 / 0 冲突，真实 net_check PASS；
  - ERC 0/0/0（fatal/error/warn）；
  - 测试点按实际引用引脚数匹配，支持 2-pin，不再落到 1-pin；
  - MCU 精确 MPN/LCSC 或用户确认，不自动替换；
  - fallback 不再默认 LCD/RTC/按键/蜂鸣器/LED；无明确外设返回 `NEEDS_MODEL_PLAN`；
  - frame/title 使用真实 EDA 回读校验，不再只信 manifest。
- WebUI：
  - 顶部 22px 悬浮通知条，不推页面；黄/红/蓝/绿分级，详情展开，X 关闭；
  - 左侧流程栏可折叠；
  - 子代理默认折叠，高透明度；展开显示全部文本输出，可单独查看；
  - MCU 候选直接提交；详情弹窗；底部固定操作按钮；
  - 模型思考深度 `Max/High/Low/Off`，模型列表读取与切换；
  - 产物 tab X 删除、阶段产物门禁、EDA 状态实时检测。
- 测试：56 passed。

### Known limits

- 少量对象不在 10 单位栅格（模块/连接器原生 2.54mm 引脚），ERC 0；
- 个别网络用标签替代长线，net_check PASS；
- BOM qty 39 vs placed instances 36（SW1 qty=4 的 spec 只引用 1 个 unit）；
- 仍无 WebUI 手工编辑原理图、完整 Gerber/PCB。

## 0.1.0-alpha.1 — 2026-12-11

### Added

- 独立本地 Agent + WebUI，一条命令启动。
- 9 阶段开发板流程：需求、主控、IO、电源、选型、原理图、PCB、制造包、上电测试。
- 模型规划 Agent：无主控白名单，输出 MCU / IO / 电源 / BOM / `REF.PIN` netlist。
- 阶段化系统提示词；选型和原理图独立审查 Agent。
- 嘉立创 EDA 系统库核对：
  - 多关键词/功能归一化；
  - 缺料/替代候选/询问用户；
  - `library_check.json`。
- datasheet 下载与事实抽取：AT89C51、DS1302 等。
- 数据驱动的嘉立创 EDA 专业版原理图生成器：
  - 只读取 `design.components` / `design.nets`；
  - 无固定 ref、固定型号、固定坐标表；
  - 基于符号真实 bbox 分块布局，A4 自动分页；
  - 分块框/标题、网络端口、电源/地标志、块内短线；
  - 重复共线段/分块框重叠检测；
  - 导出 `eda_schematic.svg` / `eda_schematic_p2.svg`；
  - 真实 `sch_Drc.check`（`eda_erc.json`）；
  - 专业版校验：`JLCEDA Pro 4.1.126`，标准版拒绝。
- Windows DPAPI 加密保存模型 Key，跨重启/升级保留。
- 运行状态条：模型、轮次、步骤、tok/s、token、缓存命中、CTX、权限 popover。

### Known limits

- 测试项目 29 个 BOM 器件放置 28 个；`U1 AT89C51-24PU` 系统库无精确型号，按规则报告 `missing`，不自动替换。
- 2 页、8 个分块、38 个网络端口、30 段连线；ERC 29 条真实 warning（0 error/fatal）。
- 缺失 MCU 使 MCU 侧网络为端口占位；完整电气正确性、手工编辑、Gerber 仍未完成。
- 缺精确 AT89C51 时使用库替代 `STC89C51RC`，需要用户确认。
- 库核对当前为询问/警告，不是强制阻塞门。
- 尚未实现 WebUI 手工编辑原理图、完整 ERC/DRC、Gerber。
