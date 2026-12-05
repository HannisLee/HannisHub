"""OpenAI Responses API (/v1/responses) 与 Chat Completions (/chat/completions) 协议双向转换。

用于让默认走 /v1/responses 的客户端（如 Codex CLI）通过中转站无缝调用仅支持
/chat/completions 的供应商（如智谱 GLM、DeepSeek、Mimo 等），支持流式 SSE、
reasoning_content 思考过程与 function_call 工具调用。
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, AsyncIterator


def _extract_text_from_parts(parts: Any) -> str:
    """将 Responses API 的内容数组尽量提取为纯文本。"""
    if isinstance(parts, str):
        return parts
    if not isinstance(parts, list):
        return json.dumps(parts, ensure_ascii=False) if parts is not None else ""
    texts: list[str] = []
    for part in parts:
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, dict):
            ptype = part.get("type")
            if ptype in {"input_text", "output_text", "text", "summary_text"}:
                texts.append(str(part.get("text") or ""))
            elif ptype == "refusal":
                texts.append(str(part.get("refusal") or ""))
            elif "text" in part:
                texts.append(str(part.get("text") or ""))
    return "\n".join(t for t in texts if t)


def _convert_content_for_chat(content: Any) -> Any:
    """将 Responses API message.content 转为 Chat Completions 兼容格式。"""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""

    converted: list[dict[str, Any]] = []
    has_non_text = False
    for part in content:
        if isinstance(part, str):
            converted.append({"type": "text", "text": part})
            continue
        if not isinstance(part, dict):
            continue
        ptype = part.get("type")
        if ptype in {"input_text", "output_text", "text"}:
            converted.append({"type": "text", "text": str(part.get("text") or "")})
        elif ptype == "refusal":
            converted.append({"type": "text", "text": str(part.get("refusal") or "")})
        elif ptype == "input_image":
            has_non_text = True
            img = part.get("image_url")
            url = img if isinstance(img, str) else str((img or {}).get("url") or "")
            if url:
                converted.append({"type": "image_url", "image_url": {"url": url}})
        elif ptype == "image_url":
            has_non_text = True
            converted.append(part)

    if not converted:
        return ""
    if not has_non_text:
        return "\n".join(str(item.get("text") or "") for item in converted)
    return converted


def responses_to_chat_request(resp_body: dict[str, Any]) -> dict[str, Any]:
    """将 OpenAI Responses API 请求体转换为 Chat Completions 请求体。"""
    messages: list[dict[str, Any]] = []

    instructions = resp_body.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        messages.append({"role": "system", "content": instructions})

    raw_input = resp_body.get("input")
    if isinstance(raw_input, str):
        messages.append({"role": "user", "content": raw_input})
    elif isinstance(raw_input, list):
        for item in raw_input:
            if isinstance(item, str):
                messages.append({"role": "user", "content": item})
                continue
            if not isinstance(item, dict):
                continue

            itype = item.get("type")
            if itype == "function_call":
                call_id = str(item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:8]}")
                raw_args = item.get("arguments", "{}")
                args_str = raw_args if isinstance(raw_args, str) else json.dumps(raw_args, ensure_ascii=False)
                tool_call = {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": str(item.get("name") or ""),
                        "arguments": args_str,
                    },
                }
                if messages and messages[-1].get("role") == "assistant" and isinstance(messages[-1].get("tool_calls"), list):
                    messages[-1]["tool_calls"].append(tool_call)
                elif messages and messages[-1].get("role") == "assistant" and not messages[-1].get("tool_calls"):
                    messages[-1]["tool_calls"] = [tool_call]
                else:
                    messages.append({"role": "assistant", "content": None, "tool_calls": [tool_call]})
                continue

            if itype == "function_call_output":
                call_id = str(item.get("call_id") or "")
                output_str = _extract_text_from_parts(item.get("output"))
                messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": output_str,
                })
                continue

            if itype in {"reasoning", "item_reference"}:
                continue

            # 普通消息（type == "message" 或直接带 role）
            role = str(item.get("role") or "")
            if role == "developer":
                role = "system"
            if role in {"system", "user", "assistant", "tool"}:
                msg: dict[str, Any] = {
                    "role": role,
                    "content": _convert_content_for_chat(item.get("content")),
                }
                if role == "tool" and item.get("tool_call_id"):
                    msg["tool_call_id"] = str(item["tool_call_id"])
                messages.append(msg)

    chat_body: dict[str, Any] = {
        "model": resp_body.get("model", ""),
        "messages": messages,
        "stream": bool(resp_body.get("stream", False)),
    }

    if resp_body.get("max_output_tokens") is not None:
        chat_body["max_tokens"] = resp_body["max_output_tokens"]
    elif resp_body.get("max_tokens") is not None:
        chat_body["max_tokens"] = resp_body["max_tokens"]

    for field in ("temperature", "top_p", "stop"):
        if resp_body.get(field) is not None:
            chat_body[field] = resp_body[field]

    # 转换 function 工具定义，跳过国内供应商不支持的内置工具类型（web_search/custom/namespace 等）
    raw_tools = resp_body.get("tools")
    if isinstance(raw_tools, list):
        chat_tools: list[dict[str, Any]] = []
        for tool in raw_tools:
            if not isinstance(tool, dict):
                continue
            if tool.get("type") != "function":
                continue
            if isinstance(tool.get("function"), dict):
                chat_tools.append({"type": "function", "function": tool["function"]})
            elif tool.get("name"):
                fn_obj: dict[str, Any] = {
                    "name": str(tool["name"]),
                    "parameters": tool.get("parameters") or {"type": "object", "properties": {}},
                }
                if tool.get("description"):
                    fn_obj["description"] = str(tool["description"])
                chat_tools.append({"type": "function", "function": fn_obj})
        if chat_tools:
            chat_body["tools"] = chat_tools
            tool_choice = resp_body.get("tool_choice")
            if isinstance(tool_choice, str):
                chat_body["tool_choice"] = tool_choice
            elif isinstance(tool_choice, dict) and tool_choice.get("type") == "function" and tool_choice.get("name"):
                chat_body["tool_choice"] = {
                    "type": "function",
                    "function": {"name": str(tool_choice["name"])},
                }

    return chat_body


def _format_usage(raw_usage: Any) -> dict[str, int]:
    if not isinstance(raw_usage, dict):
        return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    in_tok = int(raw_usage.get("prompt_tokens") or raw_usage.get("input_tokens") or 0)
    out_tok = int(raw_usage.get("completion_tokens") or raw_usage.get("output_tokens") or 0)
    total_tok = int(raw_usage.get("total_tokens") or (in_tok + out_tok))
    return {"input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": total_tok}


def chat_json_to_responses_json(chat_data: dict[str, Any], fallback_model: str = "") -> dict[str, Any]:
    """将非流式 Chat Completions JSON 转换为 Responses API JSON。"""
    resp_id = f"resp_{uuid.uuid4().hex[:24]}"
    created_at = int(chat_data.get("created") or time.time())
    model = str(chat_data.get("model") or fallback_model)
    output: list[dict[str, Any]] = []

    choices = chat_data.get("choices")
    msg = choices[0].get("message", {}) if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}

    reasoning = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
    if reasoning:
        output.append({
            "id": f"rs_{uuid.uuid4().hex[:16]}",
            "type": "reasoning",
            "status": "completed",
            "summary": [{"type": "summary_text", "text": reasoning}],
        })

    content = str(msg.get("content") or "")
    if content:
        output.append({
            "id": f"msg_{uuid.uuid4().hex[:16]}",
            "type": "message",
            "status": "completed",
            "role": "assistant",
            "content": [{"type": "output_text", "text": content, "annotations": []}],
        })

    for tc in (msg.get("tool_calls") or []):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        call_id = str(tc.get("id") or f"call_{uuid.uuid4().hex[:8]}")
        output.append({
            "id": f"fc_{uuid.uuid4().hex[:16]}",
            "type": "function_call",
            "status": "completed",
            "call_id": call_id,
            "name": str(fn.get("name") or ""),
            "arguments": str(fn.get("arguments") or "{}"),
        })

    return {
        "id": resp_id,
        "object": "response",
        "created_at": created_at,
        "status": "completed",
        "model": model,
        "output": output,
        "usage": _format_usage(chat_data.get("usage")),
    }


def _sse_event(event_type: str, payload: dict[str, Any]) -> bytes:
    payload = {"type": event_type, **payload}
    return f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


async def chat_sse_to_responses_sse(
    line_iter: AsyncIterator[str],
    fallback_model: str = "",
) -> AsyncIterator[bytes]:
    """将上游 Chat Completions SSE 行流实时转换为标准 OpenAI Responses API SSE 事件流。"""
    resp_id = f"resp_{uuid.uuid4().hex[:24]}"
    created_at = int(time.time())
    model = fallback_model
    seq = 0

    def emit(event_type: str, data: dict[str, Any]) -> bytes:
        nonlocal seq
        out = _sse_event(event_type, {"sequence_number": seq, **data})
        seq += 1
        return out

    base_resp = {
        "id": resp_id,
        "object": "response",
        "created_at": created_at,
        "status": "in_progress",
        "model": model,
        "output": [],
    }
    yield emit("response.created", {"response": base_resp})
    yield emit("response.in_progress", {"response": base_resp})

    output_items: list[dict[str, Any]] = []
    next_output_index = 0

    # 思考过程状态
    reasoning_idx: int | None = None
    reasoning_id = ""
    reasoning_buf: list[str] = []

    # 文本回复状态
    msg_idx: int | None = None
    msg_id = ""
    msg_buf: list[str] = []

    # 工具调用状态：key 为上游 tool_calls[i].index
    tool_states: dict[int, dict[str, Any]] = {}
    usage_raw: Any = None

    def close_reasoning() -> list[bytes]:
        nonlocal reasoning_idx
        if reasoning_idx is None:
            return []
        full_text = "".join(reasoning_buf)
        item = {
            "id": reasoning_id,
            "type": "reasoning",
            "status": "completed",
            "summary": [{"type": "summary_text", "text": full_text}],
        }
        output_items.append(item)
        idx = reasoning_idx
        reasoning_idx = None
        return [
            emit("response.reasoning_summary_text.done", {
                "item_id": reasoning_id,
                "output_index": idx,
                "summary_index": 0,
                "text": full_text,
            }),
            emit("response.output_item.done", {"output_index": idx, "item": item}),
        ]

    def close_message() -> list[bytes]:
        nonlocal msg_idx
        if msg_idx is None:
            return []
        full_text = "".join(msg_buf)
        part = {"type": "output_text", "text": full_text, "annotations": []}
        item = {
            "id": msg_id,
            "type": "message",
            "status": "completed",
            "role": "assistant",
            "content": [part],
        }
        output_items.append(item)
        idx = msg_idx
        msg_idx = None
        return [
            emit("response.output_text.done", {
                "item_id": msg_id,
                "output_index": idx,
                "content_index": 0,
                "text": full_text,
            }),
            emit("response.content_part.done", {
                "item_id": msg_id,
                "output_index": idx,
                "content_index": 0,
                "part": part,
            }),
            emit("response.output_item.done", {"output_index": idx, "item": item}),
        ]

    async for raw_line in line_iter:
        line = raw_line.strip()
        if not line or not line.startswith("data:"):
            continue
        payload_str = line[5:].strip()
        if payload_str == "[DONE]":
            break
        try:
            chunk = json.loads(payload_str)
        except json.JSONDecodeError:
            continue
        if not isinstance(chunk, dict):
            continue

        if chunk.get("model"):
            model = str(chunk["model"])
        if chunk.get("usage"):
            usage_raw = chunk["usage"]

        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices:
            continue
        first = choices[0]
        if not isinstance(first, dict):
            continue
        delta = first.get("delta")
        if not isinstance(delta, dict):
            continue

        # 1. reasoning_content / reasoning
        r_delta = delta.get("reasoning_content") or delta.get("reasoning")
        if isinstance(r_delta, str) and r_delta:
            if reasoning_idx is None:
                reasoning_idx = next_output_index
                next_output_index += 1
                reasoning_id = f"rs_{uuid.uuid4().hex[:16]}"
                reasoning_buf = []
                yield emit("response.output_item.added", {
                    "output_index": reasoning_idx,
                    "item": {
                        "id": reasoning_id,
                        "type": "reasoning",
                        "status": "in_progress",
                        "summary": [],
                    },
                })
            reasoning_buf.append(r_delta)
            yield emit("response.reasoning_summary_text.delta", {
                "item_id": reasoning_id,
                "output_index": reasoning_idx,
                "summary_index": 0,
                "delta": r_delta,
            })

        # 2. 文本正文 delta.content
        c_delta = delta.get("content")
        if isinstance(c_delta, str) and c_delta:
            for ev in close_reasoning():
                yield ev
            if msg_idx is None:
                msg_idx = next_output_index
                next_output_index += 1
                msg_id = f"msg_{uuid.uuid4().hex[:16]}"
                msg_buf = []
                yield emit("response.output_item.added", {
                    "output_index": msg_idx,
                    "item": {
                        "id": msg_id,
                        "type": "message",
                        "status": "in_progress",
                        "role": "assistant",
                        "content": [],
                    },
                })
                yield emit("response.content_part.added", {
                    "item_id": msg_id,
                    "output_index": msg_idx,
                    "content_index": 0,
                    "part": {"type": "output_text", "text": "", "annotations": []},
                })
            msg_buf.append(c_delta)
            yield emit("response.output_text.delta", {
                "item_id": msg_id,
                "output_index": msg_idx,
                "content_index": 0,
                "delta": c_delta,
            })

        # 3. 工具调用 delta.tool_calls
        t_deltas = delta.get("tool_calls")
        if isinstance(t_deltas, list) and t_deltas:
            for ev in close_reasoning():
                yield ev
            for ev in close_message():
                yield ev
            for tc in t_deltas:
                if not isinstance(tc, dict):
                    continue
                tc_idx = int(tc.get("index", 0))
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                state = tool_states.get(tc_idx)
                if state is None:
                    out_idx = next_output_index
                    next_output_index += 1
                    item_id = f"fc_{uuid.uuid4().hex[:16]}"
                    call_id = str(tc.get("id") or f"call_{uuid.uuid4().hex[:8]}")
                    name = str(fn.get("name") or "")
                    state = {
                        "output_index": out_idx,
                        "item_id": item_id,
                        "call_id": call_id,
                        "name": name,
                        "args": [],
                    }
                    tool_states[tc_idx] = state
                    yield emit("response.output_item.added", {
                        "output_index": out_idx,
                        "item": {
                            "id": item_id,
                            "type": "function_call",
                            "status": "in_progress",
                            "call_id": call_id,
                            "name": name,
                            "arguments": "",
                        },
                    })
                else:
                    if tc.get("id") and not state["call_id"]:
                        state["call_id"] = str(tc["id"])
                    if fn.get("name") and not state["name"]:
                        state["name"] = str(fn["name"])

                arg_delta = fn.get("arguments")
                if isinstance(arg_delta, str) and arg_delta:
                    state["args"].append(arg_delta)
                    yield emit("response.function_call_arguments.delta", {
                        "item_id": state["item_id"],
                        "output_index": state["output_index"],
                        "delta": arg_delta,
                    })

    # 收尾：关闭所有未完成的输出项
    for ev in close_reasoning():
        yield ev
    for ev in close_message():
        yield ev
    for tc_idx in sorted(tool_states):
        state = tool_states[tc_idx]
        full_args = "".join(state["args"])
        item = {
            "id": state["item_id"],
            "type": "function_call",
            "status": "completed",
            "call_id": state["call_id"],
            "name": state["name"],
            "arguments": full_args,
        }
        output_items.append(item)
        yield emit("response.function_call_arguments.done", {
            "item_id": state["item_id"],
            "output_index": state["output_index"],
            "arguments": full_args,
        })
        yield emit("response.output_item.done", {
            "output_index": state["output_index"],
            "item": item,
        })

    # 按 output_index 排序并发送 response.completed
    final_response = {
        "id": resp_id,
        "object": "response",
        "created_at": created_at,
        "status": "completed",
        "model": model,
        "output": output_items,
        "usage": _format_usage(usage_raw),
    }
    yield emit("response.completed", {"response": final_response})
