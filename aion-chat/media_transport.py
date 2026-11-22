"""对主动语音保留原始字节范围，让浏览器能读到音频时长。"""

from starlette.middleware.gzip import GZipMiddleware


class MediaAwareGZipMiddleware(GZipMiddleware):
    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (scope["type"] == "http" and path.startswith("/api/tts/audio/")
                and path.endswith("_expressive")):
            # MP3 已压缩；再压缩 206 的正文会让 Content-Range
            # 仍指向原始文件，但传出去的却不是对应的原始字节。
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)
