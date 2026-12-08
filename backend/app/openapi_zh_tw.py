"""OpenAPI 文件的繁體中文（台灣用語）顯示轉換。

只轉換給人閱讀的文字：title、summary、description、tag 名稱；不改欄位名稱、路徑、enum、example、default、
模型 ID 或任何會被程式讀取的值。轉換規則與用戶端／管理端一致（OpenCC s2twp + 本產品的用語修正）。
OpenCC 套件不可用時保留原文並記錄警告，不影響 API 運作。
"""
from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any, Callable

logger = logging.getLogger(__name__)

# 與 frontend/src/i18n/scriptConverter.ts 相同的用語修正
_POST_FIXES = (("賬", "帳"), ("引數", "參數"), ("解除安裝", "卸載"))
_TEXT_KEYS = {"title", "summary", "description"}
_HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}


@lru_cache(maxsize=1)
def _converter() -> Callable[[str], str] | None:
    try:
        from opencc import OpenCC
    except ImportError:
        logger.warning("未安裝 opencc-python-reimplemented，API 文件維持簡體中文")
        return None
    base = OpenCC("s2twp")

    def convert(text: str) -> str:
        result = base.convert(text)
        for old, new in _POST_FIXES:
            result = result.replace(old, new)
        return result

    return convert


def to_traditional(text: str) -> str:
    """把一段簡體顯示文字轉成繁體（台灣用語）；無中文或轉換器不可用時原樣返回。"""
    convert = _converter()
    if convert is None or not isinstance(text, str) or not any("㐀" <= ch <= "鿿" for ch in text):
        return text
    return convert(text)


def _convert_schema(node: Any) -> None:
    """遞迴轉換 JSON Schema 的 title／description；不碰 properties 的鍵名、enum、example、default。"""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _TEXT_KEYS and isinstance(value, str):
                node[key] = to_traditional(value)
            elif key in {"enum", "example", "examples", "default", "const", "pattern", "format", "$ref"}:
                continue
            else:
                _convert_schema(value)
    elif isinstance(node, list):
        for item in node:
            _convert_schema(item)


def convert_openapi_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """就地轉換整份 OpenAPI 文件的顯示文字並返回。tag 名稱轉換後，各 operation 的 tags 同步轉換以保持分組一致。"""
    if _converter() is None:
        return schema
    info = schema.get("info") or {}
    for key in ("title", "summary", "description"):
        if isinstance(info.get(key), str):
            info[key] = to_traditional(info[key])
    for tag in schema.get("tags") or []:
        tag["name"] = to_traditional(tag.get("name", ""))
        if isinstance(tag.get("description"), str):
            tag["description"] = to_traditional(tag["description"])
    for path_item in (schema.get("paths") or {}).values():
        for method, operation in path_item.items():
            if method not in _HTTP_METHODS or not isinstance(operation, dict):
                continue
            operation["tags"] = [to_traditional(tag) for tag in operation.get("tags", [])]
            for key in ("summary", "description"):
                if isinstance(operation.get(key), str):
                    operation[key] = to_traditional(operation[key])
            for parameter in operation.get("parameters", []):
                if isinstance(parameter.get("description"), str):
                    parameter["description"] = to_traditional(parameter["description"])
                _convert_schema(parameter.get("schema"))
            body = operation.get("requestBody")
            if isinstance(body, dict):
                if isinstance(body.get("description"), str):
                    body["description"] = to_traditional(body["description"])
                for media in (body.get("content") or {}).values():
                    _convert_schema(media.get("schema"))
            for response in (operation.get("responses") or {}).values():
                if isinstance(response.get("description"), str):
                    response["description"] = to_traditional(response["description"])
    for component in ((schema.get("components") or {}).get("schemas") or {}).values():
        _convert_schema(component)
    return schema
