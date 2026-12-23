import json
import logging
import math
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

# 只允许直接解析单文件的解封装器，避免伪装成音频的播放列表再打开其他文件。
_AUDIO_FORMATS = 'mp3,wav,flac,ogg,aac,aiff,amr,ape,asf,wv,caf,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm'


def _audio_info(result: dict) -> dict[str, int | float]:
    streams = result.get('streams') if isinstance(result, dict) else None
    if not isinstance(streams, list) or not streams or not isinstance(streams[0], dict):
        return {}
    stream = streams[0]
    info = {}
    for source in (stream, result.get('format')):
        if not isinstance(source, dict):
            continue
        try:
            duration = float(str(source.get('duration')))
        except ValueError:
            continue
        if math.isfinite(duration) and duration > 0:
            info['duration_s'] = duration
            break
    for key in ('sample_rate', 'channels'):
        try:
            value = int(str(stream.get(key)))
        except ValueError:
            continue
        if value > 0:
            info[key] = value
    return info


def probe_audio(path: Path) -> dict[str, int | float]:
    """在线程中探测刚上传的本地副本，不从对象存储回源。"""
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        result = subprocess.run(
            [
                'ffprobe',
                '-v', 'error',
                '-protocol_whitelist', 'file',
                '-format_whitelist', _AUDIO_FORMATS,
                '-probesize', '1048576',
                '-analyzeduration', '2000000',
                '-select_streams', 'a:0',
                '-show_entries', 'stream=duration,sample_rate,channels:format=duration',
                '-of', 'json',
                '-i', str(path.absolute()),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=5,
        )
        return _audio_info(json.loads(result.stdout))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        log.debug('音频元数据探测失败，保留原始上传结果：%s', type(exc).__name__)
        return {}
