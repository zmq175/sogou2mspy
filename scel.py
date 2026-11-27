"""解析搜狗细胞词库 .scel 文件。"""
from __future__ import annotations

import struct


def _u16(d: bytes, o: int) -> int:
    return struct.unpack_from("<H", d, o)[0]


def _text(d: bytes, start: int, end: int) -> str:
    return d[start:end].decode("utf-16le", "ignore").split("\0", 1)[0]


def info(d: bytes) -> dict:
    return {
        "name": _text(d, 0x130, 0x338),
        "type": _text(d, 0x338, 0x540),
        "desc": _text(d, 0x540, 0xD40),
    }


def parse(d: bytes) -> list[tuple[str, list[str], int]]:
    """返回 [(词语, [拼音音节...], 排名)]，同一个词可能带不同读音出现多次。

    排名取自扩展信息的前 2 字节。在“网络流行新词”里，排名越大的词越新、越生僻，
    越小的越常见（比如“发票”），常见词微软拼音本来就会打。
    """
    if d[:12] not in (bytes.fromhex("401500004443530101000000"),
                      bytes.fromhex("401500004543530101000000")):
        raise ValueError("不是搜狗细胞词库 .scel 文件")
    group_count = struct.unpack_from("<i", d, 0x120)[0]
    pos = 0x1540
    py_count = struct.unpack_from("<i", d, pos)[0]
    pos += 4
    table: dict[int, str] = {}
    for _ in range(py_count):
        idx, size = _u16(d, pos), _u16(d, pos + 2)
        table[idx] = d[pos + 4: pos + 4 + size].decode("utf-16le")
        pos += 4 + size

    out: list[tuple[str, list[str], int]] = []
    for _ in range(group_count):
        if pos + 4 > len(d):
            break
        same, py_len = _u16(d, pos), _u16(d, pos + 2)
        pos += 4
        keys = struct.unpack_from("<%dH" % (py_len // 2), d, pos)
        pos += py_len
        syllables = [table.get(k, "") for k in keys]
        for _ in range(same):
            wlen = _u16(d, pos)
            word = d[pos + 2: pos + 2 + wlen].decode("utf-16le", "ignore")
            pos += 2 + wlen
            ext_len = _u16(d, pos)  # 扩展信息，通常 10 字节
            rank = _u16(d, pos + 2) if ext_len >= 2 else 0
            pos += 2 + ext_len
            if all(syllables):
                out.append((word, syllables, rank))
    return out
