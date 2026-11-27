"""一键更新流程：下载搜狗细胞词库，合并进微软拼音自学习词库。

实测得到的几个约束（微软没有文档）:
- 词库由 ctfmon.exe 里的 ChsPinyinDS.dll 持有，它启动时读一次文件，之后只往回写。
  所以要先写文件、再强制结束 ctfmon（系统会马上自动拉起新的），否则改动会被内存里的旧数据覆盖。
- 总词条数上限 20000。超过一条，或者时间戳在未来，输入法都会把整个词库清空。
  所以每次写完都要检查输入法有没有接受，没接受就自动恢复备份。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

import scel
import udl

APP_DIR = Path(__file__).resolve().parent
CONFIG = APP_DIR / "config.json"
STATE = APP_DIR / "state.json"
BACKUP_DIR = APP_DIR / "backup"
CACHE_DIR = APP_DIR / "cache"
KEEP_BACKUPS = 10
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULT_CONFIG = {
    # 按优先级排列：前面的词库先占位置
    "dicts": [
        {"id": 4, "name": "网络流行新词"},
    ],
    # 给微软拼音自己学新词留出的空位
    "headroom": 1000,
}


class Rejected(RuntimeError):
    pass


def udl_path() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "InputMethod" / "Chs" / "ChsPinyinUDL.dat"


def load_config() -> dict:
    if not CONFIG.exists():
        CONFIG.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
    cfg = {**DEFAULT_CONFIG, **json.loads(CONFIG.read_text(encoding="utf-8"))}
    cfg["headroom"] = max(200, int(cfg["headroom"]))
    return cfg


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {}


def save_state(state: dict) -> None:
    STATE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def key_str(e: udl.Entry) -> str:
    return e.word + "|" + ",".join(map(str, e.pinyin))


def download(d: dict) -> bytes:
    url = "https://pinyin.sogou.com/d/dict/download_cell.php?" + urllib.parse.urlencode(
        {"id": d["id"], "name": d["name"]})
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    scel.parse(data)  # 下载到的不是 scel（比如错误页面）时直接报错
    CACHE_DIR.mkdir(exist_ok=True)
    (CACHE_DIR / f"{d['id']}.scel").write_bytes(data)
    return data


def is_hanzi_word(word: str) -> bool:
    return all("\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" for ch in word)


def candidates(cfg: dict, log, ts: int) -> list[udl.Entry]:
    """按配置顺序、每个词库内从新到旧，返回去重后的候选词条。"""
    out, seen = [], set()
    for d in cfg["dicts"]:
        log(f"下载「{d['name']}」…")
        items = scel.parse(download(d))
        items.sort(key=lambda x: -x[2])
        ok = 0
        for word, syl, _rank in items:
            if not is_hanzi_word(word) or any(s[:1].isupper() for s in syl):
                continue
            e = udl.make_entry(word, syl, ts)
            if e is None or e.key in seen:
                continue
            seen.add(e.key)
            out.append(e)
            ok += 1
        log(f"  {len(items)} 条，可用 {ok} 条")
    return out


def backup(src: Path) -> Path:
    dst = BACKUP_DIR / time.strftime("%Y%m%d-%H%M%S")
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.parent.glob("ChsPinyinUDL.dat*"):
        if f.is_file():
            shutil.copy2(f, dst / f.name)
    olds = sorted(p for p in BACKUP_DIR.iterdir() if p.is_dir())
    for p in olds[:-KEEP_BACKUPS]:
        shutil.rmtree(p, ignore_errors=True)
    return dst


def ime_running() -> bool:
    # tasklist 输出是系统代码页（GBK），按字节匹配，避免解码出错
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq ctfmon.exe", "/NH"],
                       capture_output=True, creationflags=NO_WINDOW)
    return b"ctfmon.exe" in r.stdout


def restart_ime() -> None:
    """强制结束持有词库的 ctfmon（不让它把内存里的旧词库写回），并确保它重新跑起来。

    系统通常会在几十毫秒内自动拉起新的 ctfmon，新进程从磁盘读词库。
    """
    for exe in ("ctfmon.exe", "ChsIME.exe"):
        subprocess.run(["taskkill", "/F", "/IM", exe], capture_output=True, creationflags=NO_WINDOW)
    for _ in range(7):
        time.sleep(0.3)
        if ime_running():
            return
    # 直接 CreateProcess 启动 ctfmon 会报“需要提升”，要走 ShellExecute
    ctfmon = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "ctfmon.exe"
    try:
        os.startfile(str(ctfmon))
    except OSError:
        subprocess.run(["schtasks", "/Run", "/TN", r"\Microsoft\Windows\TextServicesFramework\MsCtfMonitor"],
                       capture_output=True, creationflags=NO_WINDOW)
    for _ in range(10):
        time.sleep(0.3)
        if ime_running():
            return
    raise RuntimeError("输入法服务 ctfmon 没能自动启动，请注销后重新登录 Windows。")


def put_file(path: Path, data: bytes) -> None:
    for target in (path, path.with_name(path.name + ".bak")):
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)


def swap_in(path: Path, data: bytes) -> bool:
    """先写文件、再结束旧 ctfmon，这样重启后的新进程只可能读到新文件。

    旧进程恰好在写入和结束之间保存了一次的话，文件会被覆盖，检测到就重来。
    返回 False 表示没写成功或者被输入法拒绝（文件被清空），调用方负责恢复。
    """
    for _ in range(3):
        put_file(path, data)
        restart_ime()
        got = path.read_bytes()
        if got == data:
            return True
        try:
            if not udl.read(str(path)):
                return False  # 被新进程判为损坏并清空
        except ValueError:
            return False
    return False


def accepted(path: Path, expect: int, wait: float = 6.0) -> bool:
    """新 ctfmon 读到不接受的文件时，会立刻把它重写成空词库。"""
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(0.5)
        try:
            if len(udl.read(str(path))) != expect:
                return False
        except (OSError, ValueError):
            continue  # 正在被重写
    return True


def run(log=print) -> dict:
    cfg = load_config()
    state = load_state()
    path = udl_path()
    if not path.exists():
        raise FileNotFoundError(f"找不到微软拼音词库文件：{path}")

    ts = udl.now_ts()
    cands = candidates(cfg, log, ts)
    cand_keys = {key_str(e) for e in cands}
    imported: dict[str, int] = state.get("imported", {})

    current = udl.read(str(path))

    # 以前导入、一次都没用过（时间戳没变）、搜狗也已经下架的词，轮换出去
    keep, rotated = [], 0
    for e in current:
        k = key_str(e)
        if imported.get(k) == e.ts and k not in cand_keys:
            rotated += 1
        else:
            keep.append(e)
    # 用过的导入词（时间戳被输入法更新了）已经算你自己的词，不再跟踪
    kept_ts = {key_str(e): e.ts for e in keep}
    imported = {k: v for k, v in imported.items() if kept_ts.get(k) == v}

    have = {e.key for e in keep}
    room = max(0, udl.HARD_LIMIT - cfg["headroom"] - len(keep))
    fresh = [e for e in cands if e.key not in have]
    added = fresh[:room]
    final = keep + added
    result = {"before": len(current), "after": len(final), "added": len(added),
              "rotated": rotated, "left_out": len(fresh) - len(added), "backup": None}

    if not (added or rotated):
        if result["left_out"]:
            log(f"词库已满（{len(final)} 条，上限 {udl.HARD_LIMIT}，其中留 {cfg['headroom']} 条给输入法自学习），"
                f"有 {result['left_out']} 条新词放不进去。没用过的导入词会在搜狗下架后自动腾出位置。")
        else:
            log("没有新词，词库已是最新。")
        return result

    bdir = backup(path)
    result["backup"] = str(bdir)
    log("写入中，输入法会暂停一两秒…")
    if not (swap_in(path, udl.build(final)) and accepted(path, len(final))):
        if not swap_in(path, (bdir / path.name).read_bytes()):
            raise RuntimeError(f"写入失败，自动恢复也没成功。请点“撤销上次更新”，或手动把 {bdir} 里的文件复制回 {path.parent}")
        raise Rejected("微软拼音没有接受新词库，已自动恢复原词库。")

    for e in added:
        imported[key_str(e)] = e.ts
    state["imported"] = imported
    state["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_state(state)

    log(f"完成：新增 {len(added)} 条，轮换掉 {rotated} 条没用过的旧词，"
        f"词库现有 {len(final)} / {udl.HARD_LIMIT} 条。")
    if result["left_out"]:
        log(f"空间不够，还有 {result['left_out']} 条较旧、较常见的词没放进去。")
    return result


def restore_latest(log=print) -> None:
    olds = sorted(p for p in BACKUP_DIR.iterdir()
                  if p.is_dir() and not p.name.endswith("-used")) if BACKUP_DIR.exists() else []
    if not olds:
        raise FileNotFoundError("没有可用的备份")
    src = olds[-1]
    path = udl_path()
    if not swap_in(path, (src / path.name).read_bytes()):
        raise RuntimeError(f"恢复失败，请手动把 {src} 里的文件复制回 {path.parent}")
    src.rename(src.with_name(src.name + "-used"))  # 再点一次撤销会恢复到更早的备份
    log(f"已恢复到 {src.name} 更新之前的状态")
