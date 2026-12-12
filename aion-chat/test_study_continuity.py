import asyncio
import json
from unittest.mock import AsyncMock, Mock, patch

import pytest

from study import autonomous, recaps
from study.coread_client import CoreadError
from system_logs import is_private_model_call


def step(tool, **args):
    return {"tool": tool, "args": {"book_id": 3, **args}}


def passage():
    return {"book": "样书", "edition": "abc", "fragments": [
        {"paragraph_idx": 5, "start_offset": 0, "end_offset": 3000, "content": "甲📚" + "风" * 2997}]}


def test_only_explicit_stop_moves_and_links_actual_reading():
    asks = AsyncMock(side_effect=[step("open_book"), step("continue_reading"),
                                  step("confirm_reading", stop=[5, 3100]), step("confirm_reading", stop=[5, 3]),
                                  {"action": "done", "impression": "明天我也想去看河。"}])
    api = AsyncMock(side_effect=[{"book": "样书", "edition": "abc", "thread": {"content": "上次的问题"}},
                                 passage(), {"ok": True}])
    with patch.object(autonomous, "_tool", api):
        result = asyncio.run(autonomous.visit("aion", asks))
    assert result["read"] and result["study_source"] == "cr:abc:text:5.0.3"
    assert api.await_count == 3
    assert api.await_args.args[2] == {"book_id": 3, "edition": "abc",
                                      "ranges": [{"paragraph_idx": 5, "start_offset": 0, "end_offset": 3}]}
    assert "上次的问题" in asks.await_args.args[0] and "风" * 2997 in asks.await_args.args[0]
    assert "上次的问题" not in json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("failure", [None, CoreadError("拒绝"), TimeoutError(), {"ok": False}])
def test_interrupted_visit_does_not_infer_read(failure):
    api = AsyncMock(side_effect=[passage(), failure])
    with patch.object(autonomous, "_tool", api):
        result = asyncio.run(autonomous.visit("connor", AsyncMock(side_effect=[
            step("continue_reading"), step("confirm_reading", through=True), TimeoutError()])))
    assert not result["read"] and not result["recent_thought"] and not result["study_source"]
    assert api.await_count == 2


def test_reading_thought_can_go_to_private_room_only():
    save = AsyncMock()
    with patch("rooms.create_room_note", save), patch.object(autonomous, "_tool", AsyncMock(return_value=passage())):
        result = asyncio.run(autonomous.visit("connor", AsyncMock(side_effect=[
            step("continue_reading"), step("private_room_note", content="我想回去走走。"),
            {"action": "done"}])))
    assert save.await_args.args == ("connor",)
    assert save.await_args.kwargs["status"] == "private" and not result["read"]
    assert "走走" not in str(result)


def test_helper_receives_only_original_and_never_falls_back():
    import config
    model = next(key for key in recaps.options() if config.MODELS[key]["provider"] == "codex_cli")
    cfg = recaps.RecapConfig(model=model)
    sent = []

    async def fake(messages, key, meta, **kwargs):
        assert key == model and not kwargs["include_device_context"]
        assert is_private_model_call() and meta["_ephemeral_session"]
        sent.extend(messages)
        yield '{"detail":"观察","brief":"风","evidence":"河"}'

    fragments = [{"paragraph_idx": 1, "content": "河", "private": "不发送"}]
    with patch("ai_providers.stream_ai", fake):
        assert asyncio.run(recaps.summarize(cfg, fragments, {}))["evidence"] == "河"
        for bad in [recaps.RecapConfig(mode="off", model=model), recaps.RecapConfig(model="missing")]:
            with pytest.raises(ValueError):
                asyncio.run(recaps.summarize(bad, fragments, {}))
    assert len(sent) == 2 and "不发送" not in str(sent)


def test_background_drops_a_late_result_after_switch_off():
    cfg = recaps.RecapConfig(model="old")
    owner = Mock(return_value={"lease": "once", "edition": "abc", "fragments": []})
    with patch.object(recaps, "client", return_value=Mock(owner=owner)), \
            patch.object(recaps, "current", side_effect=[cfg, recaps.RecapConfig(mode="off")]), \
            patch.object(recaps, "summarize", AsyncMock(return_value={"brief": "不要写"})):
        asyncio.run(recaps.process_one(cfg))
    assert owner.call_count == 1


def test_chat_uses_only_the_intersection_and_rechecks_sources():
    from active_memory_search import extract_memory_search_requests, search_actor_memories
    source = "cr:" + "a" * 32 + ":comment:13"
    _, requests = extract_memory_search_requests("[MEMORY_SEARCH:河|study] [MEMORY_SEARCH:河|open=" + source + "]")
    assert requests[0].study
    owner = Mock(side_effect=[{"hits": [{"title": "样书", "content": "河", "source": source}]}, {"hits": []}])
    with patch("study.coread_client.client", return_value=Mock(owner=owner)):
        assert not asyncio.run(search_actor_memories("aion", requests))
        results = asyncio.run(search_actor_memories("aion", requests, study_audience=("aion", "connor")))
    assert len(results) == 1 and results[0].raw["study"]
    assert owner.call_args.args[2]["source"] == source
    assert all(c.args[2]["audience"] == ["aion", "connor"] for c in owner.call_args_list)


def test_failed_helper_releases_job_without_trying_another_provider():
    cfg = recaps.RecapConfig(model="test")
    owner = Mock(side_effect=[{"lease": "once", "edition": "abc", "fragments": []}, {"ok": True}])
    failure = AsyncMock(side_effect=TimeoutError)
    with patch.object(recaps, "client", return_value=Mock(owner=owner)), \
            patch.object(recaps, "current", return_value=cfg), patch.object(recaps, "summarize", failure):
        with pytest.raises(TimeoutError):
            asyncio.run(recaps.process_one(cfg))
    failure.assert_awaited_once()
    assert owner.call_args.args[2] == {"lease": "once", "edition": "abc", "failed": True}


def test_private_study_only_selected_expression_leaves_isolated_actor():
    from active_memory_search import extract_memory_search_requests, search_actor_memories
    _, requests = extract_memory_search_requests("[MEMORY_SEARCH:窗|own_study]")
    reader = Mock()
    reader.ai_tool.return_value = {"hits": [{"content": "无人知晓的私人脉络", "source": "cr:x"}]}

    async def reflect(actor, messages):
        assert is_private_model_call() and actor == "connor"
        assert "无人知晓" in str(messages)
        return '{"share":true,"words":"我想出去走走。"}'

    with patch("study.chat_context.client", return_value=reader), \
            patch("autonomy._actor_context", AsyncMock(return_value=[])), patch("autonomy._call_actor", reflect):
        assert not asyncio.run(search_actor_memories("connor", requests, study_audience=("aion",)))
        rows = asyncio.run(search_actor_memories("connor", requests, study_audience=("connor",)))
        assert rows[0].content == "我想出去走走。" and "无人知晓" not in str(rows)
        reader.ai_tool.assert_called_once_with("search_study", {"personal": True, "query": "窗", "limit": 6}, reader="connor")
        reader.owner.assert_not_called()
        with patch("autonomy._call_actor", AsyncMock(return_value='{"words":"不分享"}')):
            assert not asyncio.run(search_actor_memories("connor", requests, study_audience=("connor",)))


def test_deep_review_includes_all_chapters_and_no_extra_fields():
    rows = [dict(start=[n], end=[n], detail="甲" * 3500, brief=str(n), evidence="甲", private="不要传") for n in range(10)]
    generate = AsyncMock(return_value={"content": "综合前情"})
    with patch.object(recaps, "_generate", generate):
        assert asyncio.run(recaps.synthesize(recaps.RecapConfig(), rows)) == {"content": "综合前情"}
    batches = [c.args[2]["接续篇章"] for c in generate.await_args_list]
    assert len(batches) > 1 and [r["brief"] for batch in batches for r in batch] == list(map(str, range(10)))
    assert "不要传" not in str(batches)
