#!/usr/bin/env python3
"""把 txt / md / docx 里的文字切段，逐段用 edge-tts 合成，拼成一个 MP3。

用法: python3 synth.py <输入文件> <输出mp3> <音色> <语速> [进度文件]

进度以 JSON 写进进度文件，插件端轮询它显示进度。
"""
import asyncio
import json
import os
import re
import sys
import tempfile
import zipfile

import edge_tts

from lyrics import clean_timed_lines, write_lrc, write_tagged_mp3

# 单段目标长度。实测：段越短请求越多，但每段合成快得多，
# 整体明显更快（2500 字：120 字/段约 3 秒，380 字/段要 11 秒）。
CHUNK_CHARS = 120

# 超短段下限：低于它的残段并进上一段，避免半句单独成一个停顿。
MIN_CHUNK = 30

# 并发请求数。单次请求固定开销约 1.3 秒，靠并发把它摊薄：
# 实测 4479 字，并发 8 → 8.4 秒，16 → 4.6 秒，24 → 3.4 秒，再高收益很小。
CONCURRENCY = 24

# edge-tts 当前输出固定为 24 kHz / 48 kbps 单声道 MP3。
# 用字节数换算每段时长，便于把各段的句子时间戳拼成整篇时间轴。
MP3_BITRATE_BPS = 48_000
# edge-tts 边界时间单位是 100 纳秒 tick。
TICKS_PER_SECOND = 10_000_000


# ---------------------------------------------------------------- 文本读取

def read_plain(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def read_docx(path):
    """从 word/document.xml 里抽文字，保留段落和换行。

    docx 里的文字按 <w:p> 分段，<w:t> 是文字片段，<w:tab> 是制表符，
    <w:br> 是手动换行。不读批注、页眉页脚和脚注。
    """
    from xml.etree import ElementTree as ET

    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path) as z:
        try:
            xml = z.read("word/document.xml")
        except KeyError:
            raise ValueError("这个 docx 里没有正文") from None

    root = ET.fromstring(xml)
    body = root.find(f"{W}body")
    if body is None:
        raise ValueError("这个 docx 里没有正文")

    paras = []
    for p in body.iter(f"{W}p"):
        buf = []
        for node in p.iter():
            if node.tag == f"{W}t":
                buf.append(node.text or "")
            elif node.tag == f"{W}tab":
                buf.append(" ")
            elif node.tag in (f"{W}br", f"{W}cr"):
                buf.append("\n")
        line = "".join(buf).strip()
        if line:
            paras.append(line)
    return "\n\n".join(paras)


def read_any(path):
    """按扩展名或文件头判断格式；docx 是 zip，靠文件头更可靠。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".docx":
        return read_docx(path)
    with open(path, "rb") as f:
        head = f.read(4)
    if head[:2] == b"PK":  # zip 容器，按 docx 处理
        return read_docx(path)
    return read_plain(path)


# ---------------------------------------------------------------- 分段

def normalize(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u3000", " ").replace("\t", " ")
    text = re.sub(r"[ ]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def split_sentences(block):
    """按中文/英文句末标点切句，标点留在句尾。"""
    parts = re.split(r"(?<=[。！？!?；;…])", block)
    return [p.strip() for p in parts if p.strip()]


def chunkify(text):
    """先按空行和句末标点拆成句子，再把句子打包到 CHUNK_CHARS 左右。

    不按空行直接成段：docx/长文里一段常常只有一两句，按段走会产生大量
    极短请求，反而更慢，停顿也碎。
    """
    sentences = []
    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if not block:
            continue
        for sent in split_sentences(block):
            # 没有标点的超长单句硬切，避免单次请求过大
            while len(sent) > CHUNK_CHARS * 2:
                sentences.append(sent[: CHUNK_CHARS * 2])
                sent = sent[CHUNK_CHARS * 2 :]
            if sent.strip():
                sentences.append(sent.strip())

    chunks = []
    buf = ""
    for sent in sentences:
        if buf and len(buf) + len(sent) > CHUNK_CHARS:
            chunks.append(buf)
            buf = sent
        else:
            buf += sent
    if buf.strip():
        chunks.append(buf.strip())
    return merge_short(chunks)


def merge_short(chunks, floor=MIN_CHUNK):
    """把过短的残段并到相邻段，避免「很多人以为，」这种半句单独成段、
    中间插一个不自然的停顿。"""
    merged = []
    buf = ""
    for chunk in chunks:
        buf = f"{buf}{chunk}" if not buf else f"{buf}\n{chunk}"
        # 够长就单独成段；不够长就继续攒着，等凑够或到末尾
        if len(buf) >= floor:
            merged.append(buf)
            buf = ""
    if buf:
        if merged:
            merged[-1] = f"{merged[-1]}\n{buf}"
        else:
            merged.append(buf)
    return [c for c in merged if c.strip()]


# ---------------------------------------------------------------- 进度

def write_progress(path, **kw):
    if not path:
        return
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(kw, f, ensure_ascii=False)
    except OSError:
        pass


# ---------------------------------------------------------------- 主流程

async def main():
    src, dst, voice, rate = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
    progress_path = sys.argv[5] if len(sys.argv) > 5 else ""

    try:
        text = normalize(read_any(src))
    except Exception as exc:  # noqa: BLE001
        write_progress(progress_path, stage="error", message=f"读不了这个文件：{exc}")
        return 4

    if not text:
        write_progress(progress_path, stage="error", message="文件里没有可朗读的文字")
        return 2

    chunks = chunkify(text)
    total = len(chunks)
    write_progress(progress_path, stage="start", done=0, total=total, chars=len(text))

    tmpdir = tempfile.mkdtemp(prefix="tts-")
    pieces = [os.path.join(tmpdir, f"{i:04d}.mp3") for i in range(len(chunks))]
    lock = asyncio.Lock()
    state = {"done": 0}

    async def render(index, chunk):
        """第 index 段合成到 pieces[index]；同时收集逐句时间戳；失败重试三次。"""
        last = None
        for attempt in range(3):
            try:
                boundaries = []
                communicate = edge_tts.Communicate(
                    chunk,
                    voice,
                    rate=rate,
                    boundary="SentenceBoundary",
                )
                with open(pieces[index], "wb") as piece_file:
                    async for part in communicate.stream():
                        if part.get("type") == "audio":
                            piece_file.write(part.get("data") or b"")
                        elif part.get("type") == "SentenceBoundary":
                            boundaries.append(
                                {
                                    "text": str(part.get("text") or ""),
                                    "offset": int(part.get("offset") or 0),
                                }
                            )
                async with lock:
                    state["done"] += 1
                    write_progress(
                        progress_path,
                        stage="running",
                        done=state["done"],
                        total=total,
                        chars=len(text),
                    )
                return {"boundaries": boundaries}
            except Exception as exc:  # noqa: BLE001
                last = exc
                await asyncio.sleep(1.2 * (attempt + 1))
        return last

    try:
        sem = asyncio.Semaphore(CONCURRENCY)

        async def worker(index, chunk):
            async with sem:
                return await render(index, chunk)

        results = await asyncio.gather(*(worker(i, c) for i, c in enumerate(chunks)))
        for i, result in enumerate(results):
            if not isinstance(result, dict):
                write_progress(
                    progress_path,
                    stage="error",
                    done=state["done"],
                    total=total,
                    message=f"第 {i + 1} 段没合成成功：{type(result).__name__}",
                )
                return 3

        # 把每段的句子边界换算成整篇时间轴。没有边界时退回按段显示。
        timed_lines = []
        cursor_ms = 0
        for i, chunk in enumerate(chunks):
            boundaries = results[i].get("boundaries") or []
            if boundaries:
                for boundary in boundaries:
                    offset_ms = round(
                        int(boundary.get("offset") or 0)
                        * 1000
                        / TICKS_PER_SECOND
                    )
                    timed_lines.append(
                        (str(boundary.get("text") or chunk), cursor_ms + offset_ms)
                    )
            else:
                timed_lines.append((chunk, cursor_ms))

            piece_bytes = os.path.getsize(pieces[i])
            cursor_ms += round(piece_bytes * 8 * 1000 / MP3_BITRATE_BPS)
        timed_lines = clean_timed_lines(timed_lines)

        # MP3 帧可以直接二进制拼接，不必重编码。
        # 先拼原始音频，再在前面写 ID3 歌词标签，避免重新压缩。
        tmp_raw = dst + ".audio.part"
        tmp_dst = dst + ".part"
        lrc_path = os.path.splitext(dst)[0] + ".lrc"
        title = os.path.splitext(os.path.basename(dst))[0]
        try:
            with open(tmp_raw, "wb") as out:
                for piece in pieces:
                    with open(piece, "rb") as pf:
                        while True:
                            buf = pf.read(1 << 20)
                            if not buf:
                                break
                            out.write(buf)

            write_tagged_mp3(
                tmp_raw,
                tmp_dst,
                title=title,
                artist=voice,
                lyrics=text,
                timed_lines=timed_lines,
            )
            try:
                write_lrc(lrc_path, title, timed_lines)
            except OSError:
                # 外挂 LRC 只是兼容兜底；即使文件系统不允许单独写，
                # MP3 里的 USLT / SYLT 歌词仍然有效。
                lrc_path = ""

            os.replace(tmp_dst, dst)
        finally:
            for temp_path in (tmp_raw, tmp_dst):
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

        write_progress(
            progress_path,
            stage="done",
            done=total,
            total=total,
            chars=len(text),
            bytes=os.path.getsize(dst),
            lyric_lines=len(timed_lines),
            lrc=lrc_path,
        )
        return 0
    finally:
        for piece in pieces:
            try:
                os.unlink(piece)
            except OSError:
                pass
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
