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


from study import passage


def test_initial_window_neighbors_and_edges():
    assert passage.initial_window(10, 100) == (5, 11)
    assert passage.initial_window(0, 6) == (0, 6)
    assert passage.initial_window(3, 6) == (0, 6)
    assert passage.initial_window(5, 6) == (0, 6)
    assert passage.initial_window(0, 1) == (0, 1)
    assert passage.initial_window(99, 100) == (94, 6)
    assert passage.initial_window(-3, 10) == (0, 6)
    assert passage.initial_window(50, 0) == (45, 11)


def test_extend_window_steps_until_edges():
    assert passage.extend_window(5, 15, 100, "before") == (0, 5)
    assert passage.extend_window(0, 15, 100, "before") is None
    assert passage.extend_window(0, 5, 20, "after") == (6, 5)
    assert passage.extend_window(0, 16, 20, "after") == (17, 3)
    assert passage.extend_window(0, 19, 20, "after") is None
    assert passage.edges(0, 5, 20) == {"at_start": True, "at_end": False}
    assert passage.edges(5, 19, 20) == {"at_start": False, "at_end": True}


def test_highlight_ranges_same_and_spanning():
    text = "书必须先被分享给 AI，AI 才能读到批注并回复。"
    start = text.index("分享给 AI")
    comments = [
        {"id": 1, "paragraph_idx": 2, "sel_start_idx": start, "sel_end_idx": start + 6,
         "selected_text": "分享给 AI", "speaker": "user"},
        {"id": 2, "paragraph_idx": 2, "sel_start_idx": None, "sel_end_idx": None,
         "selected_text": "才能读到", "speaker": "aion"},
        {"id": 3, "paragraph_idx": 1, "sel_end_para_idx": 3, "sel_start_idx": 4, "sel_end_idx": 2,
         "selected_text": "跨段", "speaker": "connor"},
        {"id": 4, "paragraph_idx": 9, "sel_start_idx": 0, "sel_end_idx": 2, "selected_text": "xx", "speaker": "user"},
    ]
    marks = {m["comment_id"]: m for m in passage.highlight_ranges(2, text, comments)}
    assert marks[1]["start"] == start and marks[1]["end"] == start + 6
    assert marks[2]["start"] == text.index("才能读到") and marks[2]["speaker"] == "aion"
    assert marks[3] == {"start": 0, "end": len(text), "comment_id": 3, "speaker": "connor"}
    assert 4 not in marks
    # start of a multi-paragraph highlight uses sel_start_idx to the end
    head = "xxxxYYYY"
    marks_head = passage.highlight_ranges(1, head, comments)
    assert marks_head == [{"start": 4, "end": 8, "comment_id": 3, "speaker": "connor"}]
    marks_tail = passage.highlight_ranges(3, "AB", comments)
    assert marks_tail == [{"start": 0, "end": 2, "comment_id": 3, "speaker": "connor"}]


def test_normalize_keeps_highlight_offsets():
    raw = [c(1, 0, "human", "note", quote="句子")]
    raw[0]["sel_start_idx"] = 2
    raw[0]["sel_end_idx"] = 4
    raw[0]["sel_end_para_idx"] = 0
    norm = threads.normalize(raw, {}, "【Lumi】")
    assert norm[0]["sel_start_idx"] == 2 and norm[0]["sel_end_idx"] == 4
