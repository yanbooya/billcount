"""LLM 文本输出 → dict/文本 的共享宽松解析工具。

设计: 格式层面宽松(围栏/前后闲扯/Python 字面量都能救回来),
值域层面严格(最终必须过各节点的 Pydantic 模型)。
"""
from __future__ import annotations

import ast
import json
import re

_FENCE_RE = re.compile(r"```(?:json|javascript)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> dict:
    """从 LLM 原始文本中抽出第一个 JSON 对象。

    依次尝试: 纯 JSON → markdown 围栏内 → 首个 {..} 平衡片段 → Python 字面量。
    全部失败抛 ValueError(由调用方按"解析失败"处理)。
    """
    candidates: list[str] = []
    stripped = text.strip()
    candidates.append(stripped)
    if m := _FENCE_RE.search(stripped):
        candidates.append(m.group(1).strip())
    frag = _balanced_object(stripped)
    if frag:
        candidates.append(frag)

    for c in candidates:
        if not c:
            continue
        try:
            obj = json.loads(c)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    # 最后兜底: 模型输出 Python dict 字面量(True/None/单引号)
    for c in candidates:
        try:
            obj = ast.literal_eval(c)  # 仅解析字面量, 不执行代码
            if isinstance(obj, dict):
                return obj
        except (ValueError, SyntaxError):
            continue
    raise ValueError(f"未找到合法 JSON 对象: {text[:200]!r}")


def _balanced_object(text: str) -> str | None:
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
    return None


def content_to_text(content) -> str:
    """AIMessage.content 归一为 str(兼容多模态分块结构)。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content
        )
    return str(content)
