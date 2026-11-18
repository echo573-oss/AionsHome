"""Unit tests for the study room's pure thread/addressing logic."""
from study import threads

NAMES = {"user": "知", "aion": "岚", "connor": "Lumi"}


def c(id, para, role, content, reply_to=None, quote="", t=None, vis="shared"):
    return {"id": id, "paragraph_idx": para, "author_role": role, "from_who": role, "content": content,
            "reply_to": reply_to, "selected_text": quote, "visibility": vis,
            "created_at": t or f"2026-11-18 00:00:{id:02d}"}


def build(raw, authorship=None):
    return threads.build(threads.normalize(raw, authorship or {}, "【Lumi】"))


def test_speakers_from_role_prefix_and_local_authorship():
    raw = [c(1, 0, "human", "a"), c(2, 0, "ai", "b"), c(3, 1, "ai", "【Lumi】hi"), c(4, 2, "ai", "x")]
    norm = threads.normalize(raw, {4: "connor"}, "【Lumi】")
    assert [m["speaker"] for m in norm] == ["user", "aion", "connor", "connor"]
    assert norm[2]["content"] == "hi"


def test_reply_thread_and_personal_footer():
    out = build([c(1, 3, "human", "note", quote="句子"), c(2, 3, "ai", "re", reply_to=1), c(3, 3, "human", "re2", reply_to=2)])
    assert [t["key"] for t in out["threads"]] == ["c1"]
    card = out["cards"]["user"][0]
    assert card["responses"] == 2 and card["thread"] == "c1"
    assert out["cards"]["aion"] == []  # replies never become personal cards
    assert out["root_of"][3] == 1


def test_same_paragraph_two_people_is_a_thread():
    out = build([c(1, 5, "human", "mine"), c(2, 5, "ai", "his"), c(3, 6, "human", "alone")])
    assert [t["key"] for t in out["threads"]] == ["p5"]
    assert {m["id"] for m in out["threads"][0]["messages"]} == {1, 2}
    assert out["cards"]["user"][1]["thread"] is None


def test_addressing_rules():
    assert threads.addressees("aion", "好呀", NAMES) == ["aion"]
    assert threads.addressees("aion", "@Lumi 你怎么看", NAMES) == ["aion", "connor"]
    assert threads.addressees("user", "补一句", NAMES) == []
    assert threads.addressees("user", "＠岚 看看", NAMES) == ["aion"]
    assert threads.addressees("connor", "@lumi @岚", NAMES) == ["connor", "aion"]
