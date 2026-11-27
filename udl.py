"""读写微软拼音自学习词库 ChsPinyinUDL.dat。

格式是根据本机文件逆向出来的，微软没有公开文档:
  0x00  12 字节魔数 55AA8881 02006000 55AA55AA
  0x0C  int32 词条数
  0x14  uint32 写入时间（从 2000-01-01 起算的秒数）
  0x46C 按首字母双字母分桶的 uint32 计数表，下标 = (c0-'a')*27 + (c1-'a')
  0x2400 起每条 60 字节:
     +0  uint32 最后使用时间（从 2000-01-01 起算的秒数）
     +4  4 字节缩写，取前 3 个音节的声母首字母，f/w 折叠为 h，n/r 折叠为 l
     +8  00 04
     +10 字数，最多 12
     +11 0x5A
     +12 词语 UTF-16LE，后面紧跟每个字的拼音表下标 uint16
  文件末尾补零到 1KB 边界
"""
from __future__ import annotations

import datetime as _dt
import struct
from dataclasses import dataclass

MAGIC = bytes.fromhex("55AA8881" "02006000" "55AA55AA")
ENTRY_BASE = 0x2400
ENTRY_SIZE = 60
BUCKET_BASE = 1132
MAX_LEN = 12
# 实测：词条总数超过 20000，微软拼音会把整个文件当成损坏，直接清空词库
HARD_LIMIT = 20000
EPOCH = _dt.datetime(2000, 1, 1)

PINYIN = (
    "a ai an ang ao ba bai ban bang bao bei ben beng bi bian biao bie bin bing bo bu ca cai can cang cao "
    "ce cen ceng cha chai chan chang chao che chen cheng chi chong chou chu chua chuai chuan chuang chui "
    "chun chuo ci cong cou cu cuan cui cun cuo da dai dan dang dao de dei den deng di dia dian diao die "
    "ding diu dong dou du duan dui dun duo e ei en eng er fa fan fang fei fen feng fiao fo fou fu ga gai "
    "gan gang gao ge gei gen geng gong gou gu gua guai guan guang gui gun guo ha hai han hang hao he hei "
    "hen heng hong hou hu hua huai huan huang hui hun huo ji jia jian jiang jiao jie jin jing jiong jiu "
    "ju juan jue jun ka kai kan kang kao ke kei ken keng kong kou ku kua kuai kuan kuang kui kun kuo la "
    "lai lan lang lao le lei leng li lia lian liang liao lie lin ling liu lo long lou lu luan lue lun "
    "luo lv ma mai man mang mao me mei men meng mi mian miao mie min ming miu mo mou mu na nai nan nang "
    "nao ne nei nen neng ni nian niang niao nie nin ning niu nong nou nu nuan nue nun nuo nv o ou pa pai "
    "pan pang pao pei pen peng pi pian piao pie pin ping po pou pu qi qia qian qiang qiao qie qin qing "
    "qiong qiu qu quan que qun ran rang rao re ren reng ri rong rou ru rua ruan rui run ruo sa sai san "
    "sang sao se sen seng sha shai shan shang shao she shei shen sheng shi shou shu shua shuai shuan "
    "shuang shui shun shuo si song sou su suan sui sun suo ta tai tan tang tao te tei teng ti tian tiao "
    "tie ting tong tou tu tuan tui tun tuo wa wai wan wang wei wen weng wo wu xi xia xian xiang xiao xie "
    "xin xing xiong xiu xu xuan xue xun ya yan yang yao ye yi yin ying yo yong you yu yuan yue yun za "
    "zai zan zang zao ze zei zen zeng zha zhai zhan zhang zhao zhe zhei zhen zheng zhi zhong zhou zhu "
    "zhua zhuai zhuan zhuang zhui zhun zhuo zi zong zou zu zuan zui zun zuo"
).split()
PY_INDEX = {p: i for i, p in enumerate(PINYIN)}
_FOLD = {"f": "h", "w": "h", "n": "l", "r": "l"}


def normalize_syllable(s: str) -> str:
    s = s.strip().lower().replace("ü", "v").replace("u:", "v")
    if s in ("lve", "nve"):
        s = s[0] + "ue"
    return s


@dataclass
class Entry:
    word: str
    pinyin: tuple[int, ...]   # 拼音表下标
    ts: int                   # 从 2000-01-01 起算的秒数
    raw: bytes | None = None  # 原始 60 字节，用来原样保留已有词条

    @property
    def key(self) -> tuple[str, tuple[int, ...]]:
        return self.word, self.pinyin

    @property
    def abbr(self) -> str:
        out = []
        for i in self.pinyin[:3]:
            c = PINYIN[i][0]
            out.append(_FOLD.get(c, c))
        return "".join(out)

    def bucket(self) -> int:
        a = self.abbr
        return (ord(a[0]) - 97) * 27 + (ord(a[1]) - 97)

    def encode(self) -> bytes:
        if self.raw is not None:
            return self.raw
        n = len(self.word)
        b = bytearray(ENTRY_SIZE)
        struct.pack_into("<I", b, 0, self.ts)
        b[4:4 + len(self.abbr)] = self.abbr.encode()
        b[8], b[9], b[10], b[11] = 0x00, 0x04, n, 0x5A
        b[12:12 + 2 * n] = self.word.encode("utf-16le")
        struct.pack_into("<%dH" % n, b, 12 + 2 * n, *self.pinyin)
        return bytes(b)


def make_entry(word: str, syllables: list[str], ts: int) -> Entry | None:
    """把词语和拼音转成词条，不符合格式要求时返回 None。"""
    if not (2 <= len(word) <= MAX_LEN) or len(syllables) != len(word):
        return None
    if any(len(ch.encode("utf-16le")) != 2 for ch in word):  # 不支持扩展区汉字
        return None
    idx = []
    for s in syllables:
        i = PY_INDEX.get(normalize_syllable(s))
        if i is None:
            return None
        idx.append(i)
    return Entry(word, tuple(idx), ts)


def now_ts() -> int:
    # 微软拼音用 UTC 时间；写入未来的时间戳会让输入法判定文件损坏并清空词库
    return int((_dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) - EPOCH).total_seconds())


def read(path: str) -> list[Entry]:
    with open(path, "rb") as f:
        d = f.read()
    if d[:12] != MAGIC:
        raise ValueError("不是微软拼音自学习词库文件（文件头不匹配）")
    cnt = struct.unpack_from("<i", d, 12)[0]
    if not (0 <= cnt <= 1_000_000) or ENTRY_BASE + cnt * ENTRY_SIZE > len(d):
        raise ValueError(f"词条数异常: {cnt}")
    out = []
    for i in range(cnt):
        e = d[ENTRY_BASE + i * ENTRY_SIZE: ENTRY_BASE + (i + 1) * ENTRY_SIZE]
        n = e[10]
        if not (1 <= n <= MAX_LEN):
            raise ValueError(f"第 {i} 条字数异常: {n}")
        word = e[12:12 + 2 * n].decode("utf-16le")
        py = struct.unpack_from("<%dH" % n, e, 12 + 2 * n)
        out.append(Entry(word, tuple(py), struct.unpack_from("<I", e, 0)[0], raw=e))
    return out


def build(entries: list[Entry]) -> bytes:
    """按首字母分桶排序（桶内顺序保持不变），生成完整文件内容。"""
    if len(entries) > HARD_LIMIT:
        raise ValueError(f"词条数 {len(entries)} 超过微软拼音上限 {HARD_LIMIT}，写入会导致词库被清空")
    ordered = sorted(entries, key=Entry.bucket)  # sorted 是稳定排序
    buf = bytearray(ENTRY_BASE)
    buf[:12] = MAGIC
    struct.pack_into("<i", buf, 12, len(ordered))
    struct.pack_into("<I", buf, 20, now_ts())
    counts: dict[int, int] = {}
    for e in ordered:
        counts[e.bucket()] = counts.get(e.bucket(), 0) + 1
    for k, v in counts.items():
        struct.pack_into("<I", buf, BUCKET_BASE + 4 * k, v)
    for e in ordered:
        buf += e.encode()
    buf += b"\0" * (-len(buf) % 1024)
    return bytes(buf)
