"""外部 Provider 取用生成参考图的短效签名入口：GET /api/ref/{token}。

令牌用途限定（单个文件）、15 分钟过期、最多 5 次取用、篡改即失效；不含登录凭据。
"""
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.services import private_media

router = APIRouter(tags=["media-ref"])


@router.get("/ref/{token}", include_in_schema=False)
async def read_reference(token: str) -> FileResponse:
    path = private_media.verify_ref(token, consume=True)
    if path is None:
        raise HTTPException(status_code=404, detail="参考图链接无效或已过期")
    return FileResponse(path, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
