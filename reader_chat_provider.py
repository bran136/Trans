"""Bounded DeepSeek chat streaming, separate from translation and speech."""
from dataclasses import dataclass, field
import json
import time

import requests

from reader_chat_context import TOOLS


class ChatError(Exception):
    """Messages suitable for display. Never expose an upstream body or credentials."""


@dataclass(frozen=True)
class Provider:
    url: str = field(repr=False)
    key: str = field(repr=False)
    name = "deepseek"


def configured(config):
    deepseek = config["deepseek"]
    key = deepseek["api_key"].strip()
    if key:
        return Provider(deepseek["base_url"].rstrip("/") + "/chat/completions", key)
    return None


def _merge_calls(calls, fragments):
    for delta in fragments:
        index = delta.get("index", 0)
        if type(index) is not int or not 0 <= index < 8:
            raise ChatError("模型发起了过多检索，请缩小问题范围")
        call = calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
        if delta.get("id"):
            call["id"] = delta["id"]
        for key in ("name", "arguments"):
            call["function"][key] += delta.get("function", {}).get(key) or ""
        if len(call["id"]) > 256 or len(call["function"]["name"]) > 80 or len(call["function"]["arguments"]) > 4096:
            raise ChatError("模型检索参数过长，请缩小问题范围")


def _completion(provider, messages, allow_local, stop, deadline, web, assistant, calls):
    # DeepSeek requires thinking mode when combining client functions and
    # server-side search. Use the lowest effort, independent of translation.
    tools = [*TOOLS] if allow_local else []
    tools.append({"type": "deepseek_web_search"})
    body = {"model": "deepseek-flash", "messages": messages, "stream": True, "max_tokens": 3072,
            "thinking": {"type": "enabled"}, "reasoning_effort": "low",
            "tools": tools, "tool_choice": "auto"}
    headers = {"Authorization": "Bearer " + provider.key, "Accept": "text/event-stream"}
    try:
        with requests.post(provider.url, headers=headers, json=body, stream=True,
                           allow_redirects=False, timeout=(6, 35)) as response:
            if response.status_code in (401, 403):
                raise ChatError("AI 服务拒绝访问，请检查密钥和模型权限")
            if response.status_code == 402:
                raise ChatError("AI 服务余额不足，请检查账户")
            if response.status_code == 429:
                raise ChatError("AI 服务请求受限，请稍后再试")
            if response.status_code == 400:
                raise ChatError("DeepSeek 未接受请求，请检查接口是否支持思考模式、联网搜索和函数调用")
            if response.status_code != 200:
                raise ChatError("AI 服务请求失败，请检查模型设置或稍后再试")
            size = 0
            reasoning = []
            for raw in response.iter_lines(chunk_size=512):
                if stop.is_set():
                    return
                if time.monotonic() > deadline:
                    raise ChatError("AI 回答超时，请稍后再试")
                size += len(raw)
                if size > 4 * 1024 * 1024:
                    raise ChatError("AI 服务响应过大，请缩小问题范围")
                if not raw.startswith(b"data:"):
                    continue
                data = raw[5:].strip()
                if data == b"[DONE]":
                    break
                event = json.loads(data.decode())
                if "error" in event:
                    raise ChatError("AI 服务返回错误，请稍后再试")
                if not event.get("choices"):
                    continue
                choice = event["choices"][0]
                delta = choice.get("delta") or {}
                # Keep only the last step for a local tool continuation. Earlier
                # steps are already included in the final server_tool_calls.
                if delta.get("reasoning_content"):
                    reasoning.append(delta["reasoning_content"])
                if choice.get("server_tool_event"):
                    if choice["server_tool_event"].get("type") == "step_reasoning_done":
                        reasoning.clear()
                    status = web.progress(choice["server_tool_event"])
                    if status:
                        yield {"type": "status", "text": status}
                if delta.get("server_tool_calls"):
                    # Retain these verbatim for the next request within this turn only.
                    assistant["server_tool_calls"] = delta["server_tool_calls"]
                if delta.get("server_tool_calls") or delta.get("annotations"):
                    web.collect(delta)
                if delta.get("content"):
                    if not isinstance(delta["content"], str):
                        raise ValueError()
                    yield {"type": "delta", "text": delta["content"]}
                if delta.get("tool_calls"):
                    _merge_calls(calls, delta["tool_calls"])
                finish = choice.get("finish_reason")
                if finish in ("stop", "tool_calls"):
                    break
                if finish == "content_filter":
                    raise ChatError("AI 服务未能回答此问题，请调整提问内容")
                if finish:
                    raise ChatError("AI 回答未完成，请缩小问题范围")
            else:
                raise ChatError("AI 连接中断，本次问答未保存")
            if calls:
                assistant["reasoning_content"] = "".join(reasoning)
    except requests.RequestException as exc:
        raise ChatError("无法连接 AI 服务或响应中断，请稍后再试") from exc
    except (ValueError, TypeError, IndexError, AttributeError, KeyError, RecursionError) as exc:
        raise ChatError("AI 服务返回格式异常，请检查模型设置") from exc


def generate(provider, context, messages, web, stop, validate):
    """At most two local tool rounds and a final answer. No automatic retries."""
    deadline = time.monotonic() + 100
    budget = 4
    for step in range(3):
        if stop.is_set():
            return
        yield {"type": "status", "text": "正在回答…"}
        validate()
        if stop.is_set():
            return
        if time.monotonic() > deadline:
            raise ChatError("AI 回答超时，请稍后再试")
        calls, text = {}, []
        allow_local = step < 2 and budget > 0
        assistant = {"role": "assistant"}
        for event in _completion(provider, messages, allow_local, stop, deadline, web, assistant, calls):
            if event["type"] == "delta":
                text.append(event["text"])
            yield event
        if stop.is_set() or not calls:
            return
        if not allow_local or any(not c["id"] or not c["function"]["name"] for c in calls.values()):
            raise ChatError("模型未能完成检索，请调整问题后再试")
        yield {"type": "status", "text": "正在查阅原文…"}
        if text:
            yield {"type": "delta", "text": "\n\n"}
        messages.append({**assistant, "content": "".join(text), "tool_calls": list(calls.values())})
        for call in calls.values():
            if stop.is_set():
                return
            function = call["function"]
            try:
                args = json.loads(function["arguments"])
            except (ValueError, RecursionError):
                args = None
            result = context.call(function["name"], args) if budget > 0 else "已达检索上限，请根据已有资料回答。"
            budget -= 1
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
