"""Unit tests for the study room's pure thread/addressing logic."""
import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import HTTPException, Request

from study import routes, threads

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


def test_same_paragraph_does_not_group_separate_notes():
    out = build([
        c(1, 5, "human", "mine"), c(2, 5, "ai", "his", vis="private"),
        c(3, 5, "human", "a real reply", reply_to=1),
    ])
    assert [t["key"] for t in out["threads"]] == ["c1"]
    assert [m["id"] for m in out["threads"][0]["messages"]] == [1, 3]
    assert out["cards"]["aion"][0]["thread"] is None


def test_missing_parent_and_cycles_are_not_discussion_roots():
    out = build([c(1, 5, "ai", "orphan", reply_to=99), c(2, 5, "ai", "cycle", reply_to=2)])
    assert out["root_of"] == {}
    assert out["threads"] == []
    assert out["cards"]["aion"] == []


def test_leave_reply_does_not_wake_anyone_even_with_mention():
    root = c(1, 5, "ai", "his")
    state = {"_comments": threads.normalize([root], {}, ""), "_root_of": {1: 1}}
    with patch.object(routes, "_book_state", AsyncMock(return_value=state)), \
         patch.object(routes, "_owner", AsyncMock(return_value={"ok": True, "id": 2})) as owner, \
         patch.object(routes.store, "record_author", Mock()), \
         patch.object(routes, "_answer", AsyncMock()) as answer:
        result = asyncio.run(routes.reply(1, routes.ReplyBody(parent_id=1, content="@Lumi 想起这段")))
    assert result["addressed"] == []
    owner.assert_awaited_once_with("/v1/books/1/comment", "POST",
                                   {"paragraph_idx": 5, "content": "@Lumi 想起这段", "reply_to": 1})
    answer.assert_not_called()


def test_invite_discussion_explicitly_schedules_only_addressed_people():
    root = c(1, 5, "ai", "his")
    state = {"_comments": threads.normalize([root], {}, ""), "_root_of": {1: 1}}
    async def run():
        result = await routes.reply(1, routes.ReplyBody(parent_id=1, content="你怎么看？", invite_discussion=True))
        await asyncio.sleep(0)
        return result
    with patch.object(routes, "_book_state", AsyncMock(return_value=state)), \
         patch.object(routes, "_owner", AsyncMock(return_value={"ok": True, "id": 2})), \
         patch.object(routes.store, "record_author", Mock()), patch.object(routes.store, "set_mark", Mock()), \
         patch.object(routes, "_answer", AsyncMock()) as answer:
        assert asyncio.run(run())["addressed"] == ["aion"]
    answer.assert_awaited_once_with(1, 2, ["aion"])


def test_invitation_cannot_publish_a_private_ancestor_or_write_a_reply():
    raw = [c(1, 5, "human", "private", vis="private"), c(2, 5, "human", "shared leaf", reply_to=1)]
    state = {"_comments": threads.normalize(raw, {}, ""), "_root_of": {1: 1, 2: 1}}
    with patch.object(routes, "_book_state", AsyncMock(return_value=state)), \
         patch.object(routes, "_owner", AsyncMock()) as owner, patch.object(routes, "_answer", AsyncMock()) as answer:
        with pytest.raises(HTTPException) as caught:
            asyncio.run(routes.reply(1, routes.ReplyBody(parent_id=2, content="@岚 你怎么看？", invite_discussion=True)))
    assert caught.value.status_code == 409
    owner.assert_not_called()
    answer.assert_not_called()


def test_model_reads_thread_as_invited_person_and_does_not_peek():
    raw = [
        c(1, 5, "human", "shared root", quote="句子"),
        c(3, 5, "human", "invitation", reply_to=1),
    ]
    mcp = Mock(side_effect=[{"comments": raw}, {"comments": []}])
    with patch.object(routes, "client", return_value=Mock(ai_tool=mcp)), \
         patch.object(routes, "_owner", AsyncMock(return_value={"book": {"title": "测试书"}})), \
         patch.object(routes, "_paragraph", AsyncMock(return_value="原文")), \
         patch("study.ai_reply.compose", AsyncMock(return_value=("", {}))) as compose, \
         patch.object(routes.store, "set_mark", Mock()):
        asyncio.run(routes._answer(1, 3, ["aion", "connor"]))
    assert [call.kwargs["reader"] for call in mcp.call_args_list] == ["aion", "connor"]
    assert all(call.args[0] == "get_thread" for call in mcp.call_args_list)
    assert compose.await_count == 1
    assert [m["id"] for m in compose.await_args.kwargs["thread_msgs"]] == [1, 3]


def test_study_proxy_requires_verified_home_or_loopback():
    def request(method, client, host, origin=None, verified=None):
        headers = [(b"host", host.encode())]
        if origin:
            headers.append((b"origin", origin.encode()))
        return Request({"type": "http", "method": method, "scheme": "http",
                        "client": (client, 12345), "headers": headers,
                        "state": {"home_verified_origin": verified}})
    with pytest.raises(HTTPException):
        asyncio.run(routes.require_study_access(request("GET", "192.0.2.1", "example.test")))
    with pytest.raises(HTTPException):
        asyncio.run(routes.require_study_access(request("POST", "192.0.2.1", "example.test",
                                                         "https://other.test", "https://example.test")))
    asyncio.run(routes.require_study_access(request("GET", "127.0.0.1", "localhost:8080")))
    asyncio.run(routes.require_study_access(request("POST", "192.0.2.1", "example.test",
                                                     "https://example.test", "https://example.test")))


def test_shelf_proxy_uses_coread_canonical_state():
    with patch.object(routes, "_owner", AsyncMock(return_value={"shelves": {"user": []}, "viewer": "user"})) as owner:
        asyncio.run(routes.shelf())
        asyncio.run(routes.shelf_action(1, routes.ShelfAction(action="invite", target="connor")))
    assert owner.await_args_list[0].args == ("/v1/shelves",)
    assert owner.await_args_list[1].args == ("/v1/shelves/1", "POST", {"action": "invite", "target": "connor"})


def test_author_id_overrides_old_prefix_and_local_label():
    note = {"id": 4, "author_role": "ai", "author_id": "aion", "content": "【Lumi】正文"}
    got = threads.normalize([note], {4: "connor"}, "【Lumi】")
    assert got[0]["speaker"] == "aion" and got[0]["content"] == "【Lumi】正文"


def test_study_context_uses_current_audience_and_is_never_in_stored_prompt():
    from study import chat_context
    from system_logs import is_private_model_call
    ref = "a" * 32
    text = f"[回到书页](/study#shelf=user&book=3&ref={ref})"
    record = {"book_id": 3, "note_id": 5, "library_generation": "library-A"}
    mcp = Mock(side_effect=[
        {"available": False},
        {"available": True, "title": "样书", "original": "已读原文", "selected_id": 5,
         "notes": [{"id": 5, "content": "只给实际收件人", "display_name": "岚"}]},
        {"available": False},
    ])
    prompts = [{"role": "user", "content": text}]
    meta = {}
    seen = []
    async def provider(messages):
        seen.append((messages, is_private_model_call(), meta.get("_ephemeral_session")))
        yield "ok"
    async def roundtrip():
        for people in [("aion", "connor"), ("aion",), ("aion",)]:
            assert [x async for x in chat_context.stream_with_study_reference(prompts, text, people, meta, provider)] == ["ok"]
    with patch.object(chat_context.store, "chat_reference", return_value=record), \
         patch.object(chat_context, "client", return_value=Mock(owner=mcp)):
        asyncio.run(roundtrip())
    assert [row.args[2]["readers"] for row in mcp.call_args_list] == [["aion", "connor"], ["aion"], ["aion"]]
    assert seen[0] == seen[2] == (prompts, False, None)
    assert seen[1][0][0]["_ctx"] == "external" and seen[1][1:] == (True, True)
    assert "只给实际收件人" in seen[1][0][0]["content"]
    assert len(prompts) == 1 and not meta


def test_private_note_is_not_encoded_into_draft_and_shared_note_is_only_opaque():
    title = {"book": {"title": "测试书"}}
    allowed = {"available": True, "generation": "library-A", "notes": [{"content": "LOCKED_FOR_LUMI"}]}
    with patch.object(routes, "_owner", AsyncMock(side_effect=[title, {"available": False}, title, allowed])), \
         patch.object(routes.store, "save_chat_reference", Mock(return_value="a" * 32)) as save:
        private = asyncio.run(routes.chat_reference(routes.ChatReferenceBody(book_id=1, note_id=1, target="group")))
        shared = asyncio.run(routes.chat_reference(routes.ChatReferenceBody(book_id=1, note_id=2, target="group")))
    assert "ref=" not in private.body.decode("utf-8")
    assert "LOCKED_FOR_LUMI" not in shared.body.decode("utf-8")
    assert "ref=" in shared.body.decode("utf-8")
    save.assert_called_once_with(1, 2, "library-A")


def test_reading_recall_uses_existing_relevant_thoughts_not_log_dump():
    import recent_thoughts
    rows = [{"source_action": "study_visit", "content": "读《雾中信》时：留白很好。", "created_at": 1},
            {"source_action": "study_visit", "content": "读《山石》时：平静。", "created_at": 2}]
    with patch.object(recent_thoughts, "list_active_recent_thoughts", AsyncMock(return_value=rows)) as feed:
        cold = asyncio.run(recent_thoughts.take_recent_thoughts_for_chat("aion", query="今天午餐吃什么"))
        warm = asyncio.run(recent_thoughts.take_recent_thoughts_for_chat("connor", query="聊聊雾中信"))
    assert not cold and "留白很好" in warm and "山石" not in warm
    assert [call.args[0] for call in feed.await_args_list] == ["aion", "connor"]


def test_shelf_notes_uses_viewer_session_and_filters_author_at_coread():
    with patch.object(routes, "_owner", AsyncMock(return_value={"notes": [], "has_more": False})) as owner:
        asyncio.run(routes.shelf_notes("connor", limit=5, offset=0))
    owner.assert_awaited_once_with("/v1/shelf-notes?author=connor&limit=5&offset=0")


def test_idle_study_can_chain_read_note_and_invite_with_own_tool_identity():
    from study import autonomous
    ask = AsyncMock(side_effect=[
        {"tool": "read_book", "args": {"book_id": 3}},
        {"tool": "record_read_ranges", "args": {"book_id": 3, "ranges": [{"paragraph_idx": 0, "start_offset": 0, "end_offset": 3}]}},
        {"tool": "add_comment", "args": {"book_id": 3, "paragraph_idx": 0, "content": "留在页边"}},
        {"tool": "invite_discussion", "args": {"book_id": 3, "comment_id": 9, "target": "connor"}},
        {"action": "done", "impression": "值得再翻一页。"},
    ])
    api = AsyncMock(side_effect=[
        {"book": "样书", "fragments": [{"paragraph_idx": 0, "start_offset": 0, "end_offset": 3, "content": "甲📚"}]},
        {"ok": True}, {"ok": True, "id": 9}, {"ok": True},
    ])
    with patch.object(autonomous, "_tool", api):
        result = asyncio.run(autonomous.visit("aion", ask))
    assert result["read"] and "样书" in result["recent_thought"]
    assert [call.args[:2] for call in api.await_args_list] == [
        ("aion", "read_book"), ("aion", "record_read_ranges"), ("aion", "add_comment"), ("aion", "invite_discussion"),
    ]


def test_idle_can_leave_without_reading_or_peeking_and_never_marks_undelivered_ranges():
    from study import autonomous
    api = AsyncMock(return_value={"ok": True})
    forbidden = {"tool": "record_read_ranges", "args": {"book_id": 1, "ranges": [
        {"paragraph_idx": 0, "start_offset": 0, "end_offset": 20}]}}
    forged_peek = {"tool": "add_comment", "args": {"book_id": 1, "reply_to": 2, "revealed": True, "content": "不得隐式偷看"}}
    ask = AsyncMock(side_effect=[forbidden, forged_peek, {"action": "done", "impression": "虚构记录"}])
    with patch.object(autonomous, "_tool", api):
        result = asyncio.run(autonomous.visit("connor", ask))
    assert not result["read"] and not result["recent_thought"]
    api.assert_not_called()


def test_idle_tool_rounds_are_bounded_and_private_material_is_not_reused_as_memory():
    from study import autonomous
    from system_logs import is_private_model_call
    async def choose(_):
        assert is_private_model_call()
        return {"tool": "get_shelf_notes", "args": {"author": "connor"}}
    calls = AsyncMock(return_value={"notes": [{"visibility": "private", "content": "私人便笺"}]})
    with patch.object(autonomous, "_tool", calls):
        result = asyncio.run(autonomous.visit("connor", choose))
    assert not result["recent_thought"]
    assert calls.await_count == autonomous._MAX_ROUNDS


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


def test_study_reader_links_escape_the_home_iframe():
    """COREAD denies iframe embedding; keep every reader entry on the existing popup path."""
    import re

    source = (routes.STATIC / "study.js").read_text(encoding="utf-8")
    reader_href = r'href="\$\{esc\((?:readingUrl\([^"\r\n]+\)|href)\)\}"'
    links = re.findall(r'<a\b[^>]*' + reader_href + r'[^>]*>', source)
    assert len(links) == 4  # discussion invite, continue, book menu, clipping title
    assert all('target="_blank"' in link and 'rel="noopener"' in link for link in links)
