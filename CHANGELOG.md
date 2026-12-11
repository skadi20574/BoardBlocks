# Changelog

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
