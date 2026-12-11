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
- 真实 `lceda-pro` 原理图草稿：
  - 创建原理图页；
  - 放置库器件；
  - 电源/地标记；
  - 关键网络连线（独立路由通道，避免中点重叠）；
  - 第二页外围器件：晶振/电容、复位、按键、蜂鸣器、LED、电源入口、ISP；
  - 导出 `eda_schematic.svg` / `eda_schematic_p2.svg`；
  - 运行真实 EDA ERC（`eda_erc.json`）。
- Windows DPAPI 加密保存模型 Key，跨重启/升级保留。
- 运行状态条：模型、轮次、步骤、tok/s、token、缓存命中、CTX、权限 popover。

### Known limits

- 当前 EDA 原理图为两页草稿：核心页 3 个器件，外围页 12 个器件；外围页尚未完整布线，约 31 个 BOM 器件未全部画入。
- 缺精确 AT89C51 时使用库替代 `STC89C51RC`，需要用户确认。
- 库核对当前为询问/警告，不是强制阻塞门。
- 尚未实现 WebUI 手工编辑原理图、完整 ERC/DRC、Gerber。
