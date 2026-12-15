import re
from collections.abc import Iterable
from typing import Literal

from catalog.services.observations import MediaTrack, PathObservation

MediaKind = Literal["audio", "video", "unknown"]

# Codec names as MediaMTX reports them, stripped of case, spaces, and punctuation:
# AAC arrives as "MPEG-4 Audio" and MP3 as "MPEG-1/2 Audio".
VIDEO_CODECS = {
    "h264",
    "h265",
    "hevc",
    "av1",
    "vp8",
    "vp9",
    "mjpeg",
    "mpeg4video",
    "mpeg12video",
    "mpeg1video",
    "mpeg2video",
}
AUDIO_CODECS = {
    "mpeg4audio",
    "mpeg4audiolatm",
    "mpeg12audio",
    "aac",
    "mp3",
    "mpeg1audio",
    "opus",
    "vorbis",
    "ac3",
    "g711",
    "g722",
    "g726",
    "lpcm",
    "pcma",
    "pcmu",
}

_CODEC_LABELS = {
    "h264": "H.264",
    "h265": "HEVC",
    "hevc": "HEVC",
    "av1": "AV1",
    "vp8": "VP8",
    "vp9": "VP9",
    "mjpeg": "MJPEG",
    "mpeg4video": "MPEG-4",
    "mpeg4audio": "AAC",
    "mpeg4audiolatm": "AAC",
    "aac": "AAC",
    "mpeg12audio": "MP3",
    "mpeg1audio": "MP3",
    "mp3": "MP3",
    "opus": "Opus",
    "vorbis": "Vorbis",
    "ac3": "AC-3",
    "lpcm": "PCM",
}

_CHANNEL_LABELS = {
    1: "Mono",
    2: "Stereo",
    6: "5.1",
    8: "7.1",
}


def _normalized_codec(codec: str) -> str:
    return re.sub(r"[^a-z0-9]", "", codec.casefold())


def media_kind_from_tracks(tracks: Iterable[MediaTrack]) -> MediaKind:
    has_audio_metadata = False
    for track in tracks:
        codec = _normalized_codec(track.codec)
        if codec in VIDEO_CODECS or track.width is not None or track.height is not None:
            return "video"
        if (
            codec in AUDIO_CODECS
            or track.sample_rate is not None
            or track.channel_count is not None
        ):
            has_audio_metadata = True
    return "audio" if has_audio_metadata else "unknown"


def effective_media_kind(recorded: str, path: PathObservation | None) -> MediaKind:
    """
    Determine what a channel carries from current tracks, falling back to the last recorded
    media kind while offline or without tracks.
    """
    observed = media_kind_from_tracks(path.tracks) if path is not None else "unknown"
    if observed != "unknown":
        return observed
    return recorded if recorded in ("audio", "video") else "unknown"


def format_track_badges(tracks: Iterable[MediaTrack]) -> tuple[str, ...]:
    """
    Convert verbose MediaMTX track metadata into concise human-readable badges such as
    ("1080p", "H.264", "Stereo", "AAC").
    """
    badges: list[str] = []
    for track in tracks:
        key = _normalized_codec(track.codec)
        label = _CODEC_LABELS.get(key, track.codec)
        is_video = key in VIDEO_CODECS or track.width is not None or track.height is not None
        if is_video:
            if track.width and track.height:
                if track.width == 3840 and track.height == 2160:
                    badges.append("4K")
                elif (
                    track.height in (2160, 1440, 1080, 720, 480, 360) and track.width > track.height
                ):
                    badges.append(f"{track.height}p")
                else:
                    badges.append(f"{track.width}x{track.height}")
            if label and label != "unknown":
                badges.append(label)
        else:
            if track.channel_count:
                badges.append(_CHANNEL_LABELS.get(track.channel_count, f"{track.channel_count}ch"))
            if label and label != "unknown":
                badges.append(label)
            if track.sample_rate and not badges:
                badges.append(_format_sample_rate(track.sample_rate))
    # Preserve order while removing duplicates across multi-track streams.
    return tuple(dict.fromkeys(badges))


def _format_sample_rate(hz: int) -> str:
    if hz % 1000 == 0:
        return f"{hz // 1000} kHz"
    if hz % 100 == 0:
        return f"{hz / 1000:.1f} kHz"
    return f"{hz} Hz"
