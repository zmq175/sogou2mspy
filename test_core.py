import json
import os
import shutil
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import core
import scel
import udl

SCEL = os.environ.get("TEST_SCEL")  # 一个真实的 .scel 样本
UDL = os.environ.get("TEST_UDL")    # 一个真实的 ChsPinyinUDL.dat 副本
quiet = lambda m: None  # noqa: E731


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        chs = self.tmp / "Microsoft" / "InputMethod" / "Chs"
        chs.mkdir(parents=True)
        self.udl = chs / "ChsPinyinUDL.dat"
        shutil.copy(UDL, self.udl)
        shutil.copy(self.udl, str(self.udl) + ".bak")
        self.scel_bytes = Path(SCEL).read_bytes()
        self.ime_rejects = False
        self.orig_count = len(udl.read(str(self.udl)))
        app = self.tmp / "app"
        app.mkdir()
        self.patches = [
            mock.patch.dict(os.environ, {"APPDATA": str(self.tmp)}),
            mock.patch.object(core, "CONFIG", app / "config.json"),
            mock.patch.object(core, "STATE", app / "state.json"),
            mock.patch.object(core, "BACKUP_DIR", app / "backup"),
            mock.patch.object(core, "CACHE_DIR", app / "cache"),
            mock.patch.object(core, "restart_ime", self.fake_start),
            mock.patch.object(core, "download", lambda d: self.scel_bytes),
            mock.patch.object(core.time, "sleep", lambda s: None),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp)

    def fake_start(self):
        # 模拟微软拼音拒绝新文件（比原始文件多词）：把词库清空；原始文件照常接受
        if self.ime_rejects and len(self.entries()) > self.orig_count:
            self.udl.write_bytes(udl.build([]))

    def entries(self):
        return udl.read(str(self.udl))

    def set_cfg(self, **kw):
        cfg = core.load_config()
        cfg.update(kw)
        core.CONFIG.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")


@unittest.skipUnless(SCEL and UDL, "需要 TEST_SCEL 和 TEST_UDL")
class RunTest(Base):
    def test_fills_to_limit_minus_headroom_newest_first(self):
        before = self.entries()
        r = core.run(log=quiet)
        after = self.entries()
        self.assertEqual(len(after), udl.HARD_LIMIT - 1000)
        self.assertEqual(r["added"], len(after) - len(before))
        self.assertGreater(r["left_out"], 0)
        # 原有词条一个不少，字节原样保留
        raw_after = {e.raw for e in after}
        self.assertTrue(all(e.raw in raw_after for e in before))
        # 选进来的是排名最高（最新）的那批
        ranks = {w: rk for w, _s, rk in scel.parse(self.scel_bytes)}
        added_words = {e.word for e in after} - {e.word for e in before}
        self.assertIn(max(ranks, key=ranks.get), added_words)
        self.assertNotIn("发票", added_words)
        # .bak 与主文件一致，且内容自洽
        self.assertEqual(self.udl.read_bytes(), Path(str(self.udl) + ".bak").read_bytes())
        self.assertEqual(udl.build(after)[24:], self.udl.read_bytes()[24:])
        for e in after:
            self.assertLessEqual(e.ts, udl.now_ts())  # 时间戳不能在未来

    def test_second_run_is_noop(self):
        core.run(log=quiet)
        r2 = core.run(log=quiet)
        self.assertEqual((r2["added"], r2["rotated"]), (0, 0))
        self.assertIsNone(r2["backup"])

    def test_rotation_keeps_used_words(self):
        core.run(log=quiet)
        state = core.load_state()
        imported = set(state["imported"])
        # 模拟用户用过其中一个导入词：输入法会更新它的时间戳
        E = self.entries()
        used = next(e for e in E if core.key_str(e) in imported)
        E = [udl.Entry(e.word, e.pinyin, e.ts + 60) if e is used else e for e in E]
        self.udl.write_bytes(udl.build(E))
        # 搜狗下周的词库换了一批：这里用空词库模拟“全部下架”
        self.scel_bytes = self._empty_scel()
        r = core.run(log=quiet)
        after = {e.word for e in self.entries()}
        self.assertEqual(r["rotated"], len(imported) - 1)
        self.assertIn(used.word, after)
        self.assertEqual(core.load_state()["imported"], {})

    def test_rejection_restores_original(self):
        original = self.udl.read_bytes()
        self.ime_rejects = True
        with self.assertRaises(core.Rejected):
            core.run(log=quiet)
        self.ime_rejects = False
        self.assertEqual(self.udl.read_bytes(), original)
        self.assertNotIn("imported", core.load_state())

    def test_retry_when_old_process_overwrites_once(self):
        original = self.udl.read_bytes()
        calls = []

        def flaky_restart():
            calls.append(1)
            if len(calls) == 1:  # 旧 ctfmon 在被结束前把旧词库存了一次
                self.udl.write_bytes(original)
        with mock.patch.object(core, "restart_ime", flaky_restart):
            r = core.run(log=quiet)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(self.entries()), r["after"])

    def test_no_letters_or_mixed_words(self):
        core.run(log=quiet)
        for e in self.entries():
            self.assertTrue(core.is_hanzi_word(e.word), e.word)

    def test_headroom_config(self):
        self.set_cfg(headroom=6000)  # 样本已有 15462 条，超过 20000-6000，不应再加
        r = core.run(log=quiet)
        self.assertEqual(r["added"], 0)
        self.assertEqual(len(self.entries()), self.orig_count)
        self.set_cfg(headroom=4000)
        r = core.run(log=quiet)
        self.assertEqual(len(self.entries()), udl.HARD_LIMIT - 4000)

    def test_restore_undoes_update(self):
        original = self.udl.read_bytes()
        core.run(log=quiet)
        self.assertNotEqual(self.udl.read_bytes(), original)
        core.restore_latest(log=quiet)
        self.assertEqual(self.udl.read_bytes(), original)
        with self.assertRaises(FileNotFoundError):
            core.restore_latest(log=quiet)

    def _empty_scel(self):
        d = bytearray(self.scel_bytes[:0x1540])
        struct.pack_into("<i", d, 0x120, 0)
        return bytes(d) + struct.pack("<i", 0)


class FormatTest(unittest.TestCase):
    def test_entry_layout(self):
        e = udl.make_entry("网络新词", ["wang", "luo", "xin", "ci"], 123)
        b = e.encode()
        self.assertEqual(len(b), 60)
        self.assertEqual(b[4:8], b"hlx\0")  # w→h, l, x
        self.assertEqual(b[8:12], bytes([0, 4, 4, 0x5A]))

    def test_rejects(self):
        self.assertIsNone(udl.make_entry("好", ["hao"], 0))            # 单字
        self.assertIsNone(udl.make_entry("你好", ["ni"], 0))           # 音节数不符
        self.assertIsNone(udl.make_entry("你好", ["ni", "xyz"], 0))    # 非法音节
        self.assertIsNotNone(udl.make_entry("略略", ["lve", "lve"], 0))  # lve → lue

    def test_hard_limit_guard(self):
        e = udl.make_entry("你好", ["ni", "hao"], 0)
        udl.build([e] * udl.HARD_LIMIT)
        with self.assertRaises(ValueError):
            udl.build([e] * (udl.HARD_LIMIT + 1))

    @unittest.skipUnless(UDL, "需要 TEST_UDL")
    def test_real_file_roundtrip(self):
        orig = Path(UDL).read_bytes()
        rebuilt = udl.build(udl.read(UDL))
        self.assertEqual(len(orig), len(rebuilt))
        self.assertEqual(orig[:20], rebuilt[:20])
        self.assertEqual(orig[24:], rebuilt[24:])


if __name__ == "__main__":
    unittest.main()
