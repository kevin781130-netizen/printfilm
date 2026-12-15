"""Project-scoped asset import and durable upload.

Studio 上传一律是私有素材：写入 ``private_media/p{project_id}/``（不在公开 static 之下），
无论 OSS 是否启用——OSS 对象为 public-read，会让私有素材可被任何人直接下载，因此不用于这类上传。
资产 URL 保持 ``/static/generated/p{id}/studio_<uuid>.<ext>``，由 GuardedStaticFiles 授权后出文件。
"""
from copy import deepcopy
import os
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.models_drama import DramaAsset, DramaProject, portable_asset_params
from app.services.drama.access import get_owned_asset
from app.services import private_media


def asset_out(asset: DramaAsset) -> dict:
    result = {key: getattr(asset, key) for key in ('id', 'name', 'type', 'asset_type', 'url', 'cover')}
    return {**result, "params": portable_asset_params(asset.params)}


async def import_asset(db: AsyncSession, project: DramaProject, user: User, source_id: int) -> DramaAsset:
    source = await db.get(DramaAsset, source_id)
    if source and source.project_id == project.id:
        return source
    source = await get_owned_asset(db, source_id, user)
    copied = DramaAsset(project_id=project.id, name=source.name, type=source.type, asset_type=source.asset_type,
                        url=source.url, cover=source.cover, params=deepcopy(portable_asset_params(source.params)))
    db.add(copied)
    await db.commit()
    await db.refresh(copied)
    return copied


_LIMITS_MB = {'image': 20, 'audio': 30, 'video': 100}
_FORMATS = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp', 'image/gif': '.gif',
            'video/mp4': '.mp4', 'video/webm': '.webm', 'video/quicktime': '.mov',
            'audio/mpeg': '.mp3', 'audio/wav': '.wav', 'audio/x-wav': '.wav', 'audio/mp4': '.m4a',
            'audio/aac': '.aac', 'audio/ogg': '.ogg', 'audio/webm': '.webm'}


def sniff_matches(content_type: str, head: bytes) -> bool:
    """按文件头魔数核对声明的 MIME，防止把脚本/可执行文件改个 Content-Type 就当媒体上传。"""
    box = head[4:8] == b'ftyp'
    riff = head[:4] == b'RIFF'
    if content_type == 'image/jpeg':
        return head[:3] == b'\xff\xd8\xff'
    if content_type == 'image/png':
        return head[:8] == b'\x89PNG\r\n\x1a\n'
    if content_type == 'image/gif':
        return head[:6] in (b'GIF87a', b'GIF89a')
    if content_type == 'image/webp':
        return riff and head[8:12] == b'WEBP'
    if content_type in ('video/mp4', 'video/quicktime', 'audio/mp4'):
        return box
    if content_type in ('video/webm', 'audio/webm'):
        return head[:4] == b'\x1a\x45\xdf\xa3'
    if content_type in ('audio/wav', 'audio/x-wav'):
        return riff and head[8:12] == b'WAVE'
    if content_type == 'audio/mpeg':
        return head[:3] == b'ID3' or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)
    if content_type == 'audio/aac':
        return len(head) > 1 and head[0] == 0xFF and head[1] & 0xF6 == 0xF0
    if content_type == 'audio/ogg':
        return head[:4] == b'OggS'
    return False


def _display_name(filename: str | None) -> str:
    """只保留文件名本身（去掉任何目录部分与控制字符），仅用于展示，绝不参与存储路径。"""
    name = (filename or '').replace('\\', '/').split('/')[-1]
    name = ''.join(ch for ch in name if ch.isprintable()).strip()
    return (name or '导入素材')[:200]


def _write_local(project_id: int, source, extension: str, limit: int) -> tuple[Path, str]:
    """原子写入私有目录：先写 .part 并 fsync，再 os.replace；任何中断都清理临时文件。"""
    folder = private_media.private_dir(project_id)
    if folder.is_symlink() or not folder.resolve().is_relative_to(private_media.PRIVATE_ROOT.resolve()):
        raise OSError('素材目录不安全')
    name = f'studio_{uuid.uuid4().hex}{extension}'
    final, partial = folder / name, folder / f'{name}.part'
    try:
        written = 0
        with open(partial, 'xb') as target:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > limit:
                    raise ValueError('文件超过大小限制')
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        os.replace(partial, final)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return final, f'/static/generated/p{project_id}/{name}'


def remove_local_upload(asset: DramaAsset, other_references: int) -> None:
    """删除资产记录后回收本机上传文件；仍被其他资产（素材库导入副本）引用时保留。"""
    if (asset.params or {}).get('source') != 'upload' or other_references:
        return
    path = private_media.resolve_private(str(asset.url or ''))
    if path:
        path.unlink(missing_ok=True)


async def upload_asset(db: AsyncSession, project: DramaProject, file: UploadFile) -> DramaAsset:
    content_type = (file.content_type or '').lower()
    if content_type not in _FORMATS:
        raise HTTPException(status_code=422, detail='请选择 PNG/JPG/WebP/GIF、MP4/WebM/MOV 或常见音频文件')
    file.file.seek(0, 2)
    size = file.file.tell()
    file.file.seek(0)
    kind = content_type.split('/')[0]
    limit = _LIMITS_MB[kind] * 1024 * 1024
    if size <= 0 or size > limit:
        raise HTTPException(status_code=422, detail=f'文件不能为空，{kind} 最大 {limit // 1024 // 1024}MB')
    head = file.file.read(16)
    file.file.seek(0)
    if not sniff_matches(content_type, head):
        raise HTTPException(status_code=422, detail='文件内容与所选类型不符，请上传真实的图片、视频或音频文件')
    extension = _FORMATS[content_type]
    try:
        local_file, url = await run_in_threadpool(_write_local, project.id, file.file, extension, limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail='素材保存失败，请稍后重试') from exc
    asset = DramaAsset(project_id=project.id, name=_display_name(file.filename), type='material',
                       asset_type=kind, url=url, cover=url if kind == 'image' else None,
                       params={'source': 'upload', 'media_metadata': {'size': size, 'content_type': content_type, 'storage': 'private'}})
    db.add(asset)
    try:
        await db.commit()
    except BaseException:
        local_file.unlink(missing_ok=True)
        raise
    await db.refresh(asset)
    return asset
