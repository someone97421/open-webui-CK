"""模型内联音视频按原件 MB 计量，Gemini 请求体沿用 MiB。"""

from math import isfinite


def media_limits(meta: dict | None) -> dict[str, int]:
    values = (meta or {}).get('media_limits')
    if not isinstance(values, dict):
        values = {}

    def size(key, default, unit):
        value = values.get(key)
        if type(value) not in (int, float) or value <= 0 or (type(value) is float and not isfinite(value * unit)):
            value = default
        return max(1, int(value * unit))

    return {
        'audio': size('audio_mb', 10, 1_000_000),
        'video': size('video_mb', 20, 1_000_000),
        'gemini': size('gemini_request_mib', 18, 1024 * 1024),
    }
