# BoardBlocks 飞线计划

> 把开发板拆成积木，再拼成你的板。

**BoardBlocks** 是一个独立运行的模块化开发板设计 Agent。它把需求、主控、IO、电源、原理图、PCB、制造包和上电测试拆成可组合的模块，让新手能拼、专业人能控。

- 项目名：**BoardBlocks 飞线计划**
- 形态：独立本地 Agent + WebUI；一行命令启动
- 模型：用户自备 API Key，支持 DeepSeek / OpenAI-compatible 服务
- EDA：嘉立创 EDA 专业版 CLI 与 `.eprj3`
- 状态：**设计方案阶段**，尚未开始实现

## 为什么叫“飞线计划”

“飞线”在硬件里是把断开的点连起来；在这里也是把需求、模块、文档和验证流程连成一条可执行路径。它既指模块之间的连接，也保留硬件调试时 0Ω/飞线的真实含义。

## P0 WebUI

![BoardBlocks P0 WebUI](docs/images/p0-webui.png)

```powershell
python -m pip install -r requirements.txt
python run.py
# http://127.0.0.1:8765
```

当前 P0 已可运行：

- 8 阶段流程与阶段轨
- 新建项目 / 一键演示 / 重新生成
- 需求、主控、IO、电源、原理图、PCB、BOM、上电测试的产物 inspector
- 板框/开槽/孔、块级 PCB 预览、电源树、BOM 表
- 对话框下方运行状态条：模型 / 推理档位 / 轮次 / 步骤 / tok/s / token / 缓存命中 / 上下文估算
- “本轮权限” popover：项目读写、EDA 探测、EDA 写入、模型 API、网络、安装、下载
- DeepSeek / OpenAI-compatible 模型设置（Key 只保存在进程内存）
- EDA 安装检测与 `doctor` 探测

**边界**：P0 的原理图/PCB 是预览产物，不是最终 `.eprj3` 写入；真实 EDA 写入、ERC/DRC、Gerber 在 P1 接入。界面和产物会明确标注 `P0 PREVIEW`，不把演示说成已完成制造。

## 设计文档

- [系统设计方案](docs/design.md)

## 和 FirstLight 的关系

同目录下的 `FirstLight` 是上一轮技术验证原型，仅保留为 EDA CLI / 网表解析的参考，不属于本项目运行时，也不会混入 BoardBlocks 的品牌与仓库结构。BoardBlocks 以本目录为根。

## 第一版聚焦

第一版先把**开发板设计闭环**做扎实：需求、主控、IO、电源、原理图、PCB、制造包、上电测试。未验证的能力不写进验收承诺；模块系统会为后续扩展保留接口。
