"""虚构对话的可见性回放：只调用本地渲染、布局和协议转换，不调用模型。"""
import os
import sys
import tempfile
from pathlib import Path
from statistics import mean
from unittest.mock import patch


def carry(refs, current, visible, limit, budget):
    """refs 只存有序来源键。visible 代表本轮经过授权、有效性检查后的最新投影。"""
    fresh = {memory_entry_fingerprint(visible[k]) for k in current if k in visible}
    kept = []
    for key in reversed(refs):
        if key not in visible or len(kept) >= limit:
            continue
        line = visible[key]
        fp = memory_entry_fingerprint(line)
        if fp in fresh or len(line) + 1 > budget:
            continue
        kept.append(key)
        fresh.add(fp)
        budget -= len(line) + 1
    return kept[::-1]


def check_boundaries():
    # 同文异源只在展示时合并；撤销、更正、不可读、当前已注入、隔离及预算。
    scopes = {("甲", "房一", "私密", 1): [1, 2, 3]}
    refs = next(iter(scopes.values()))
    for key in [("乙", "房一", "私密", 1), ("甲", "房二", "私密", 1),
                ("甲", "房一", "群聊", 1), ("甲", "房一", "私密", 2)]:
        assert not carry(scopes.get(key, []), [], {1: "旧"}, 8, 100)
    assert carry(refs, [], {1: "新", 2: "新 "}, 8, 100) == [2]
    assert carry(refs, [1], {1: "新", 2: "新 "}, 8, 100) == []
    assert carry(refs, [], {}, 8, 100) == []
    assert carry(refs, [], {1: "改正", 2: "过长条目"}, 8, 3) == [1]


def replay(mode, size):
    # 仅合成实验：全部历史均有权限；宽历史组主动扩大读取范围，不绕过用户限制。
    wide = mode in ("全量", "扩窗")
    limit, budget = {"现状": (0, 0), "全量": (1000, 10**6),
                     "有限": (12, 2400), "扩窗": (12, 2400)}[mode]
    turns = {1: "展览的暗号定为三下轻敲。", 4: "今天落选了，想安静坐会儿。",
             9: "场地不许用电。", 12: "路过旧站台，忽然有点想家。",
             20: "想做一个不催人振作的展览入口。", 26: "互动装置怎么供能？",
             34: "你还记得我们说好怎么进门吗？", 36: "想给这个展览留一种声音。"}
    # 探针不把答案放进当前问题。分别考察早期召回、情绪、硬约束、暗号、晚期召回。
    probes = {12: "铜铃", 20: "落选", 26: "不许用电", 34: "三下轻敲", 36: "雨棚滴答"}
    visible, refs, history = {}, [], []
    lengths, prefixes, answers = [], [], []
    previous = ""
    for i in range(1, 37):
        if i == 14:
            visible[2] = "往事：是蓝杯，不是上次记的颜色。"
            visible.pop(3)
        if i == 18:
            visible.pop(5)  # 共享撤销
        current = []
        if i % 2 or i == 2:
            cue = {1: "外婆家的风吹铜铃", 2: "旧红杯", 3: "已删旧票",
                   5: "撤销的剪报", 29: "车站雨棚滴答"}.get(i, "散步")
            visible[i] = f"- 虚构往事（春日第{i}天，来源卡{i}）：{cue}。" + "河边有棵开花的树。" * 15
            current = [i]
        if i == 8:
            current = [1]  # 重复召回：本轮只发一份
        old = carry(refs, current, visible, limit, budget)
        data = []
        if old:
            data.append(context_message(CTX_MEMORY, "[本次谈话曾想起，非当前状态]\n" +
                                        "\n".join(visible[k] for k in old)))
        if current:
            data.append(context_message(CTX_MEMORY, "[相关记忆]\n" + visible[current[0]]))
        history.append({"sender": "user", "source": "private", "created_at": 1700000000 + i * 60,
                        "content": turns.get(i, f"第{i}段讨论：") + "我们看看纸张透光和风的方向。" * size})
        timeline = render_merged_timeline(history if mode == "全量" else history[-(60 if wide else 30):], "connor")
        messages = [context_message(CTX_PERSONA, "你是虚构的策展搭档。"),
                    context_message(CTX_RUNTIME, f"此刻状态#{i}#"), *data, *timeline]
        laid = apply_prompt_cache_layout(messages, enabled=True, scope_key=f"{mode}-{size}",
                                         stabilize_window=mode != "全量")
        # 模拟普通消息适配器，与实际 Gemini 文本适配器逐条对照。
        plain = [m["content"] for m in laid]
        gemini = [m["content"] for m in laid if m["role"] == "system"] + [
            part["text"] for m in build_gemini_contents(laid) for part in m["parts"]]
        assert plain == gemini
        text = "\n".join(plain)
        assert text.count("此刻状态#") == 1 and f"此刻状态#{i}#" in text
        assert text.count("铜铃") <= 1
        if i >= 14:
            assert "旧红杯" not in text and "已删旧票" not in text
        if i == 14 and limit:
            assert "蓝杯" in text
        if i >= 18:
            assert "撤销的剪报" not in text
        if i in probes:
            answers.append(int(probes[i] in text))
        lengths.append(len(text))
        if previous:
            prefixes.append(len(os.path.commonprefix((previous, text))))
        previous = text
        refs = list(dict.fromkeys(old + current))
        history.append({"sender": "connor", "source": "private", "created_at": 1700000020 + i * 60,
                        "content": f"第{i}份草图。" + "窗边的光可以照进来。" * size})
    print(mode, size, round(mean(lengths)), max(lengths), round(mean(prefixes)), answers)
    return prefixes, sum(answers)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "aion-chat"))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        os.environ.update(AIONSHOME_DATA_DIR=str(root), AIONSHOME_LIFE_DIARY_ROOT=str(root / "notes"),
                          CODEX_HOME=str(root / "cli"))
        import config
        import database
        assert all(Path(p).resolve().is_relative_to(root)
                   for p in (config.DATA_DIR, config.DB_PATH, database.DB_PATH))
        from ai_providers import build_gemini_contents
        from context_blocks import CTX_MEMORY, CTX_PERSONA, CTX_RUNTIME, apply_prompt_cache_layout, context_message
        from context_builder import render_merged_timeline
        from session_cache_helpers import memory_entry_fingerprint

        check_boundaries()
        print("方案 填充倍数 平均字符 峰值字符 平均相邻共同前缀字符 五项线索可见性")
        with patch("context_builder._timeline_display_names", return_value=("甲", "乙", "丙")):
            for size in (40, 160):
                baseline, a = replay("现状", size)
                _, b = replay("全量", size)
                limited, c = replay("有限", size)
                _, d = replay("扩窗", size)
                assert baseline == limited
                assert (a, b, c, d) == (0, 5, 2, 4)
