from __future__ import annotations

import json
from typing import Any

from . import eda, providers


def _estimate_context(project: dict[str, Any]) -> tuple[int, int]:
    # A deliberately rough, local-only estimate. It is labeled as an estimate
    # in the UI, never presented as provider-reported usage.
    payload = {
        "messages": project.get("messages", []),
        "artifacts": project.get("artifacts", {}),
    }
    chars = len(json.dumps(payload, ensure_ascii=False))
    tokens = max(0, chars // 4)
    budget = 128_000
    return tokens, min(100, round(tokens / budget * 100))


def build(project: dict[str, Any]) -> dict[str, Any]:
    cfg = providers.public_config()
    stats = project.get("stats") or {}
    demo = cfg["provider"] == "demo" or not cfg["has_key"]
    if demo:
        display = "Demo Agent"
    elif cfg["provider"] == "deepseek":
        display = "DeepSeek-V4.1-Flash"
    else:
        display = cfg.get("model") or "Model"

    context_tokens, context_percent = _estimate_context(project)
    eda_info = eda.health()
    permissions = [
        {
            "id": "project.read",
            "label": "读取当前项目",
            "status": "granted",
            "detail": "仅当前项目目录",
        },
        {
            "id": "project.write",
            "label": "写入阶段产物",
            "status": "granted",
            "detail": "版本化写入 data/projects",
        },
        {
            "id": "eda.probe",
            "label": "探测嘉立创 EDA",
            "status": "granted" if eda_info.get("found") else "denied",
            "detail": eda_info.get("version") or "未安装",
        },
        {
            "id": "eda.write",
            "label": "写 EDA 工程 / DRC",
            "status": "planned",
            "detail": "P1 接入，当前仅预览",
        },
        {
            "id": "model.api",
            "label": "调用模型 API",
            "status": "granted" if not demo else "limited",
            "detail": "已配置 Key" if not demo else "Demo 模式，无需 Key",
        },
        {
            "id": "web.search",
            "label": "联网检索 datasheet / 规则",
            "status": "granted",
            "detail": "web_search：Bing / DuckDuckGo / 可配置端点；失败会明确报错",
        },
        {
            "id": "network.other",
            "label": "其他网络访问",
            "status": "denied",
            "detail": "仅模型 API、datasheet 下载与 web_search",
        },
        {
            "id": "shell.install",
            "label": "安装系统软件",
            "status": "denied",
            "detail": "只检测，不自动安装",
        },
        {
            "id": "export.download",
            "label": "下载产物",
            "status": "granted",
            "detail": "JSON / MD / CSV / SVG",
        },
    ]
    return {
        "model": {
            "display": display,
            "target": "DeepSeek-V4.1-Flash",
            "effort": "Max",
            "provider": cfg.get("provider", "demo"),
            "model": cfg.get("model", ""),
            "demo": demo,
        },
        "session": {
            "rounds": int(stats.get("rounds") or 0),
            "steps": int(stats.get("steps") or 0),
            "tokens": stats.get("tokens"),
            "tok_per_s": stats.get("tok_per_s"),
            "cache_hit": stats.get("cache_hit"),
            "context_tokens": context_tokens,
            "context_percent": context_percent,
            "started_at": stats.get("started_at"),
        },
        "permissions": permissions,
        "eda": eda_info,
    }
