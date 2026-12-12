"""Canonical IDs and predicates for local media-engine channels.

Legacy IDs remain stable. ComfyUI receives dedicated opt-in slots so it can be
enabled independently without creating another GPU lease manager.
"""

LOCAL_VIDEO_CHANNEL_ID = "local-video"
LOCALAI_IMAGE_CHANNEL_ID = "localai-image"
LOCAL_COMFYUI_IMAGE_CHANNEL_ID = "local-comfyui-image"
LOCAL_COMFYUI_VIDEO_CHANNEL_ID = "local-comfyui-video"

LOCAL_IMAGE_CHANNEL_IDS = frozenset({
    LOCALAI_IMAGE_CHANNEL_ID,
    LOCAL_COMFYUI_IMAGE_CHANNEL_ID,
})
LOCAL_VIDEO_CHANNEL_IDS = frozenset({
    LOCAL_VIDEO_CHANNEL_ID,
    LOCAL_COMFYUI_VIDEO_CHANNEL_ID,
})
LOCAL_ENGINE_CHANNEL_IDS = LOCAL_IMAGE_CHANNEL_IDS | LOCAL_VIDEO_CHANNEL_IDS

# These new slots are deliberately created disabled. Operators enable them
# explicitly in System Settings after applying a compatible Profile.
DEDICATED_COMFYUI_CHANNEL_IDS = frozenset({
    LOCAL_COMFYUI_IMAGE_CHANNEL_ID,
    LOCAL_COMFYUI_VIDEO_CHANNEL_ID,
})

LOCAL_ENGINE_CHANNEL_IDS_ORDERED = (
    LOCAL_VIDEO_CHANNEL_ID,
    LOCALAI_IMAGE_CHANNEL_ID,
    LOCAL_COMFYUI_VIDEO_CHANNEL_ID,
    LOCAL_COMFYUI_IMAGE_CHANNEL_ID,
)


def is_local_image_channel(channel_id: str | None) -> bool:
    return bool(channel_id and channel_id in LOCAL_IMAGE_CHANNEL_IDS)


def is_local_video_channel(channel_id: str | None) -> bool:
    return bool(channel_id and channel_id in LOCAL_VIDEO_CHANNEL_IDS)


def is_local_engine_model_id(model_id: str | None) -> bool:
    value = (model_id or "").strip()
    return any(value.startswith(f"{channel_id}:") for channel_id in LOCAL_ENGINE_CHANNEL_IDS)
