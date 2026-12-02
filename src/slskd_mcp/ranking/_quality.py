"""Quality of one shared file: its tier (or none) and its display label."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from slskd_mcp.domain import QualityTier, SharedFile

AUDIO_EXTENSIONS = frozenset(
    {"flac", "mp3", "m4a", "aac", "ogg", "opus", "wav", "ape", "wv", "alac", "aiff", "aif", "wma"}
)

# Average bitrate a VBR file needs to count as LAME V0 (V0 averages around 245 kbps).
_V0_MIN_KBPS = 220


@dataclass(frozen=True)
class FileQuality:
    tier: QualityTier | None
    label: str
    bit_depth_unknown: bool = False


def is_audio(f: SharedFile) -> bool:
    return f.extension in AUDIO_EXTENSIONS


def file_quality(f: SharedFile) -> FileQuality:
    ext = f.extension
    if ext == "flac":
        return _flac(f)
    if ext == "mp3":
        return _mp3(f)
    if ext in ("m4a", "aac"):
        kbps = f.bit_rate
        if kbps is None:
            return FileQuality(None, "AAC ?" if ext == "aac" else "M4A")
        return FileQuality(QualityTier.AAC_256 if kbps >= 256 else None, f"AAC {kbps}")
    if ext == "ogg":
        return FileQuality(QualityTier.OGG, f"OGG {f.bit_rate}" if f.bit_rate else "OGG")
    return FileQuality(None, ext.upper())


def flac_tier(bit_depth: int) -> QualityTier:
    """FLAC deeper than 16-bit is the `flac-24` tier."""
    return QualityTier.FLAC_24 if bit_depth > 16 else QualityTier.FLAC


def unaccepted_tier(
    format: str, bit_depth: int | None, accepted: Collection[QualityTier]
) -> QualityTier | None:
    """The tier a file's real quality falls in, when that tier is not in `accepted`; else None.

    `format` and `bit_depth` are what was read from the audio itself (beets names formats
    `FLAC`, `MP3`…, matched here regardless of case). Only FLAC with a known bit depth is judged:
    the bit depth is the one thing a shared listing can misreport that decides the tier.
    """
    if format.casefold() != "flac" or not bit_depth:
        return None
    tier = flac_tier(bit_depth)
    return None if tier in accepted else tier


def _flac(f: SharedFile) -> FileQuality:
    if f.bit_depth is None:
        return FileQuality(QualityTier.FLAC, "FLAC ?-bit", bit_depth_unknown=True)
    tier = flac_tier(f.bit_depth)
    label = f"FLAC {f.bit_depth}-bit"
    if f.sample_rate:
        label += f" / {f.sample_rate / 1000:g} kHz"
    return FileQuality(tier, label)


def _mp3(f: SharedFile) -> FileQuality:
    kbps = f.bit_rate
    vbr = bool(f.is_variable_bit_rate)
    if kbps is None:
        return FileQuality(None, "MP3 ?")
    label = f"MP3 {kbps} {'VBR' if vbr else 'CBR'}"
    if vbr:
        tier = QualityTier.MP3_V0 if kbps >= _V0_MIN_KBPS else None
    elif kbps >= 320:
        tier = QualityTier.MP3_320
    elif kbps >= 256:
        tier = QualityTier.MP3_256
    else:
        tier = None
    return FileQuality(tier, label)
