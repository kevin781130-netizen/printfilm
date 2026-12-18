import os

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import engine as _db_engine
from app.database import get_db
from app.models import User
from app.services.auth import decode_token, get_user_by_id


def _sqlite_btrim(value, characters):
    # SQLite 沒有 btrim：實作等價於 Postgres btrim(value, characters)
    if value is None:
        return None
    return value.strip(characters)


def _register_sqlite_btrim_functions(engine) -> None:
    """SQLite engine 註冊 btrim，供 func.btrim 的 SQL 在 SQLite 上可用。"""
    if engine is None or engine.dialect.name != "sqlite":
        return

    from sqlalchemy import event

    def receive_connect(dbapi_connection, connection_record):
        dbapi_connection.create_function("btrim", 2, _sqlite_btrim)

    event.listen(engine.sync_engine, "connect", receive_connect)


_register_sqlite_btrim_functions(_db_engine)

security = HTTPBearer(
    auto_error=False,
    bearerFormat="JWT",
    description="站内登录令牌：通过 POST /api/auth/login 获取 access_token，請求時發送 Authorization: Bearer <access_token>。",
)

# ── 本機單人免登入開關（FILMPRINT_LOCAL_SOLO_MODE=1）──
# 注意：email-validator 會把保留網域（如 .local）判定為不合法，
# 導致 /api/auth/me 回應序列化 500，故 solo 帳號採用可通過 EmailStr 驗證的網域。
_SOLO_EMAIL = "chief-live@filmprint.app"


def _solo_mode_enabled() -> bool:
    return os.environ.get("FILMPRINT_LOCAL_SOLO_MODE") == "1"


async def _solo_origin_dependency(request: Request) -> None:
    """S3：FastAPI 依賴項， solo mode 必須帶有允許的 Origin / Host，否則 403。"""
    if _solo_mode_enabled():
        origin = request.headers.get("origin")
        if not _solo_origin_allowed(origin):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="跨站請求被拒絕")


def _solo_origin_allowed(origin: str | None) -> bool:
    """S3：僅允許本機 Origin / Host，拒絕外部跨站請求。"""
    if not origin:
        return True  # 無 Origin（本機 curl/MCP 工具）放行
    # 只允許 127.0.0.1 和 localhost（任何埠）
    lower = origin.lower()
    return (
        lower.startswith("http://127.0.0.1:") or
        lower.startswith("http://localhost:") or
        lower == "http://127.0.0.1" or
        lower == "http://localhost"
    )


async def _solo_user(db: AsyncSession) -> User:
    """取回（或自動建立）本機預設單人擁有者，絕不回 401。"""
    result = await db.execute(select(User).where(User.email == _SOLO_EMAIL))
    user = result.scalar_one_or_none()
    if not user:
        user = User(
            email=_SOLO_EMAIL,
            nickname="Chief",
            hashed_password="",  # solo 模式不使用密碼登入
            role="admin",
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
    return user


async def _user_from_bearer(db: AsyncSession, token: str) -> User | None:
    """站內 Bearer 登入令牌僅接受有效 JWT。"""
    sub = decode_token(token)
    if not sub:
        return None
    try:
        user_id = int(sub)
    except (TypeError, ValueError):
        return None
    return await get_user_by_id(db, user_id)


async def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    if creds:
        user = await _user_from_bearer(db, creds.credentials)
        if user:
            return user
        if not _solo_mode_enabled():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="登录已失效"
            )
    elif not _solo_mode_enabled():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")
    # solo mode：無憑證或憑證無效／過期，一律回本機預設單人擁有者
    # S3：跨站請求防護，必須在回傳本地使用者前檢查 Origin
    await _solo_origin_dependency(request)
    return await _solo_user(db)


async def get_current_admin(user: User = Depends(get_current_user)) -> User:
    # Require role=admin for /api/admin routes
    if (user.role or "user") != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="需要管理员权限")
    return user