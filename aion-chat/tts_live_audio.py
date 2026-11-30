"""把上游 MP3 分片交给现有播放器，完成后才发布可重播的文件。"""

import asyncio
from contextlib import aclosing
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi.responses import StreamingResponse

_live = {}
_MAX_BYTES = 32 * 1024 * 1024


class _GrowingAudio:
    def __init__(self):
        self.chunks = []
        self.size = 0
        self.finished = False
        self.complete = False
        self.changed = asyncio.Event()

    def _signal(self):
        previous = self.changed
        self.changed = asyncio.Event()
        previous.set()

    def append(self, chunk):
        self.size += len(chunk)
        if self.size > _MAX_BYTES:
            raise RuntimeError("本次语音过长，未保存不完整音频")
        self.chunks.append(chunk)
        self._signal()

    def finish(self, *, complete):
        self.complete = complete
        self.finished = True
        self._signal()

    async def read(self):
        index = 0
        while True:
            while index < len(self.chunks):
                chunk = self.chunks[index]
                index += 1
                yield chunk
            if self.finished:
                if not self.complete:
                    # 不发送正常 EOF，防止播放器把半截音频缓存成完整文件。
                    raise RuntimeError("语音流未完整结束")
                return
            await self.changed.wait()


def live_response(name: str):
    audio = _live.get(name)
    if audio is None or not audio.chunks:
        return None
    return StreamingResponse(audio.read(), media_type="audio/mpeg", headers={
        "Cache-Control": "private, no-store, no-transform",
        # MP3 不再压缩；也防止 GZip 中间件缓冲这些音频分片。
        "Content-Encoding": "identity",
        "X-Accel-Buffering": "no",
    })


async def save_streamed_audio(path: Path, chunks, on_start):
    key = path.stem
    audio = _GrowingAudio()
    temp = None
    if key in _live:
        raise RuntimeError("该语音正在合成，请等待当前请求结束")
    _live[key] = audio
    try:
        async with aclosing(chunks):
            async for chunk in chunks:
                audio.append(chunk)
                if len(audio.chunks) == 1:
                    await on_start()
        if not audio.chunks:
            raise RuntimeError("语音接口未返回音频")
        # 播放 URL 在写盘成功后保持不变；离线下载与 Range 重播仍使用完整文件。
        with NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as output:
            temp = Path(output.name)
            output.writelines(audio.chunks)
        temp.replace(path)
        audio.finish(complete=True)
    finally:
        if not audio.finished:
            audio.finish(complete=False)
        _live.pop(key, None)
        if temp is not None:
            temp.unlink(missing_ok=True)
