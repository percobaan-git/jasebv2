"""JSON serialization for Telethon entities & video attributes (replaces pickle)."""
from __future__ import annotations

import json
from typing import Any

from telethon.tl import types

_ENTITY_TYPES: dict[str, type] = {
    name: getattr(types, name)
    for name in (
        "MessageEntityBold",
        "MessageEntityItalic",
        "MessageEntityUnderline",
        "MessageEntityStrike",
        "MessageEntitySpoiler",
        "MessageEntityCode",
        "MessageEntityPre",
        "MessageEntityTextUrl",
        "MessageEntityUrl",
        "MessageEntityMention",
        "MessageEntityMentionName",
        "MessageEntityHashtag",
        "MessageEntityCashtag",
        "MessageEntityBotCommand",
        "MessageEntityEmail",
        "MessageEntityPhone",
        "MessageEntityBlockquote",
        "MessageEntityCustomEmoji",
    )
    if hasattr(types, name)
}


def serialize_entities(entities: list[Any] | None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for ent in entities or []:
        cls_name = ent.__class__.__name__
        if cls_name not in _ENTITY_TYPES:
            continue
        item: dict[str, Any] = {
            "type": cls_name,
            "offset": ent.offset,
            "length": ent.length,
        }
        for attr in ("url", "language", "user_id", "document_id", "collapsed"):
            if hasattr(ent, attr):
                val = getattr(ent, attr)
                if val is not None:
                    item[attr] = val
        result.append(item)
    return result


def deserialize_entities(entities_json: str | None) -> list[Any]:
    if not entities_json:
        return []
    raw = json.loads(entities_json)
    result: list[Any] = []
    for item in raw:
        cls = _ENTITY_TYPES.get(item.get("type", ""))
        if not cls:
            continue
        kwargs = {k: v for k, v in item.items() if k != "type"}
        try:
            result.append(cls(**kwargs))
        except TypeError:
            continue
    return result


def serialize_video_attrs(attrs: list[Any] | None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for a in attrs or []:
        if isinstance(a, types.DocumentAttributeVideo):
            result.append(
                {
                    "type": "DocumentAttributeVideo",
                    "duration": a.duration,
                    "w": a.w,
                    "h": a.h,
                    "round_message": bool(getattr(a, "round_message", False)),
                    "supports_streaming": bool(getattr(a, "supports_streaming", True)),
                }
            )
    return result


def deserialize_video_attrs(attrs_json: str | None) -> list[Any]:
    if not attrs_json:
        return []
    raw = json.loads(attrs_json)
    result: list[Any] = []
    for item in raw:
        if item.get("type") == "DocumentAttributeVideo":
            result.append(
                types.DocumentAttributeVideo(
                    duration=item.get("duration", 0),
                    w=item.get("w", 0),
                    h=item.get("h", 0),
                    round_message=bool(item.get("round_message", False)),
                    supports_streaming=bool(item.get("supports_streaming", True)),
                )
            )
    return result


def has_custom_emoji(entities: list[Any] | None) -> bool:
    custom_cls = getattr(types, "MessageEntityCustomEmoji", None)
    if custom_cls is None:
        return False
    return any(isinstance(e, custom_cls) for e in entities or [])
