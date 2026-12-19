"""给 MP3 写入内嵌歌词，并生成同名 LRC 歌词文件。

只使用 Python 标准库，不给语音工坊增加新的运行依赖。
内嵌格式为 ID3v2.4：
- USLT：完整原文，供播放器直接显示。
- SYLT：带时间戳的逐句歌词，供支持同步歌词的播放器滚动显示。
"""
from __future__ import annotations

import os
import shutil
from typing import Iterable, Sequence

TimedLine = tuple[str, int]


def _syncsafe(value: int) -> bytes:
    """把 32 位整数编码成 ID3 使用的 7-bit syncsafe 字节。"""
    if value < 0 or value > 0x0FFFFFFF:
        raise ValueError("ID3 字段过大")
    return bytes(
        (
            (value >> 21) & 0x7F,
            (value >> 14) & 0x7F,
            (value >> 7) & 0x7F,
            value & 0x7F,
        )
    )


def _utf16(text: str) -> bytes:
    """按 ID3 UTF-16LE 编码文本，并添加 BOM 和双字节结束符。"""
    return b"\xff\xfe" + str(text).encode("utf-16-le") + b"\x00\x00"


def _frame(frame_id: bytes, payload: bytes) -> bytes:
    if len(frame_id) != 4:
        raise ValueError("ID3 帧 ID 必须是 4 字节")
    return frame_id + _syncsafe(len(payload)) + b"\x00\x00" + payload


def _text_frame(frame_id: bytes, text: str) -> bytes:
    # 文本编码 1 = UTF-16 with BOM。
    return _frame(frame_id, b"\x01" + _utf16(text))


def _uslt_frame(text: str, description: str = "原文") -> bytes:
    # USLT: 编码(1) + 语言(3) + 描述 + 歌词原文。
    payload = b"\x01" + b"chi" + _utf16(description) + _utf16(text)
    return _frame(b"USLT", payload)


def _sylt_frame(lines: Sequence[TimedLine], description: str = "同步字幕") -> bytes:
    # SYLT: 编码(1) + 语言(3) + 时间格式(1) + 内容类型(1) + 描述 + 字幕行。
    # 时间格式 2 = 毫秒，内容类型 1 = lyrics。
    payload = b"\x01" + b"chi" + b"\x02" + b"\x01" + _utf16(description)
    for text, timestamp_ms in lines:
        timestamp_ms = max(0, min(0xFFFFFFFF, int(timestamp_ms)))
        payload += _utf16(text) + timestamp_ms.to_bytes(4, "big")
    return _frame(b"SYLT", payload)


def clean_timed_lines(lines: Iterable[TimedLine]) -> list[TimedLine]:
    """去掉空字幕、修正重复时间，保证时间严格递增。"""
    cleaned: list[TimedLine] = []
    previous = -1
    for raw_text, raw_timestamp in lines:
        text = str(raw_text).replace("\r", " ").replace("\n", " ").strip()
        if not text:
            continue
        timestamp = max(0, int(round(raw_timestamp)))
        if timestamp <= previous:
            timestamp = previous + 1
        cleaned.append((text, timestamp))
        previous = timestamp
    return cleaned


def build_id3v2(
    title: str,
    artist: str,
    lyrics: str,
    timed_lines: Sequence[TimedLine],
) -> bytes:
    """构造包含原文和同步字幕的 ID3v2.4 标签。"""
    frames = [
        _text_frame(b"TIT2", title),
        _text_frame(b"TPE1", artist),
        _text_frame(b"TALB", "语音工坊"),
        _text_frame(b"TCON", "朗读"),
        _uslt_frame(lyrics),
    ]
    if timed_lines:
        frames.append(_sylt_frame(timed_lines))
    body = b"".join(frames)
    return b"ID3" + b"\x04\x00" + b"\x00" + _syncsafe(len(body)) + body


def write_tagged_mp3(
    audio_path: str,
    output_path: str,
    title: str,
    artist: str,
    lyrics: str,
    timed_lines: Sequence[TimedLine],
) -> None:
    """把标签写到音频前面，生成新的 MP3；不重新编码音频。"""
    tag = build_id3v2(title, artist, lyrics, timed_lines)
    with open(audio_path, "rb") as source, open(output_path, "wb") as output:
        output.write(tag)
        shutil.copyfileobj(source, output, length=1024 * 1024)


def _lrc_timestamp(timestamp_ms: int) -> str:
    total = max(0, int(timestamp_ms))
    minutes, remainder = divmod(total, 60_000)
    seconds, milliseconds = divmod(remainder, 1_000)
    return f"{minutes:02d}:{seconds:02d}.{milliseconds // 10:02d}"


def _lrc_meta(name: str, value: str) -> str:
    safe = str(value).replace("\r", " ").replace("\n", " ").replace("]", "）").strip()
    return f"[{name}:{safe}]"


def write_lrc(
    output_path: str,
    title: str,
    timed_lines: Sequence[TimedLine],
) -> None:
    """写同名 LRC 文件，兼容只读取外挂歌词的播放器。"""
    lines = [
        _lrc_meta("ti", title),
        _lrc_meta("ar", "语音工坊"),
        _lrc_meta("al", "语音工坊"),
        _lrc_meta("by", "语音工坊"),
    ]
    lines.extend(f"[{_lrc_timestamp(timestamp)}]{text}" for text, timestamp in timed_lines)
    content = "\n".join(lines) + "\n"
    temp_path = output_path + ".part"
    with open(temp_path, "w", encoding="utf-8", newline="\n") as output:
        output.write(content)
    os.replace(temp_path, output_path)
