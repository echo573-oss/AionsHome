"""仅观察 Vertex 请求和流式用量，不参与请求构造或计费。"""
from collections import OrderedDict
from hashlib import sha256
from time import monotonic


# 每个主聊窗口只留上次派发的长度和摘要；不存正文、媒体、密钥或原始分片。
_previous = OrderedDict()


def _scope(meta, model):
    # 工具续写在父日志不可用时仍会传空的父键；试验场也复用 _conv_id。
    if not meta or "_parent_log_id" in meta or "_round_index" in meta or meta.get("_ephemeral_session"):
        return None
    room = meta.get("_room_log") or {}
    if room:
        if room.get("room_id") and room.get("actor"):
            return model, "room", room["room_id"], room["actor"]
    elif meta.get("_conv_id"):
        return model, "private", meta["_conv_id"]
    return None


def _signature(role, text):
    return role, len(text), sha256(text.encode()).digest()


def _common(left, right):
    for a, b in zip(left, right):
        if a != b:
            break
        yield a


def start(meta, model, messages, system_parts, contents):
    info = dict(usage_chunk_count=0, cached_field_seen=False, first_cached_tokens=None,
                max_cached_tokens=None, final_cached_tokens=None, cached_field_disappeared=False,
                system_chars=sum(len(p["text"]) for p in system_parts))
    key = _scope(meta, model)
    if not key:
        return info

    # 按真实协议顺序比较完整文本块。遇到媒体即停止，不把相同占位符当作相同图片。
    system = tuple(_signature("system", p["text"]) for p in system_parts)
    prefix = list(system)
    history = []
    for msg, item in zip((m for m in messages if m["role"] != "system"), contents, strict=True):
        parts = item["parts"]
        if len(parts) != 1 or "text" not in parts[0]:
            break
        sig = _signature(item["role"], parts[0]["text"])
        prefix.append(sig)
        if "_timeline_sender" in msg and "<latest_message>" not in msg["content"]:
            history.append(sig)

    now = monotonic()
    prior = _previous.pop(key, None)
    _previous[key] = (now, system, prefix, history)
    if len(_previous) > 128:
        _previous.popitem(last=False)
    if prior:
        then, old_system, old_prefix, old_history = prior
        info.update(
            request_gap_seconds=round(now - then, 3),
            system_unchanged=system == old_system,
            common_prefix_chars=sum(size for _, size, _ in _common(prefix, old_prefix)),
            stable_history_count=sum(1 for _ in _common(history, old_history)),
            history_start_changed=(history[0] != old_history[0] if history and old_history else None),
        )
    return info


def observe(info, usage):
    """只比较已收到的 usage；不为诊断等待 STOP 之后的分片。缺失与显式 0 分开。"""
    value = usage.get("cachedContentTokenCount")
    if type(value) is not int or value < 0:
        value = None
    if not info["usage_chunk_count"]:
        info["first_cached_tokens"] = value
    info["usage_chunk_count"] += 1
    info["final_cached_tokens"] = value
    if "cachedContentTokenCount" in usage:
        info["cached_field_seen"] = True
    elif info["cached_field_seen"]:
        info["cached_field_disappeared"] = True
    if value is not None:
        info["max_cached_tokens"] = max(info["max_cached_tokens"] or 0, value)
