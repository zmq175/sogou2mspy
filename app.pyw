"""搜狗词库 → 微软拼音：一键更新。"""
import os
import sys
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core  # noqa: E402


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("搜狗词库 → 微软拼音")
        root.geometry("560x380")
        font = ("Microsoft YaHei UI", 10)

        top = tk.Frame(root, padx=12, pady=12)
        top.pack(fill="x")
        self.btn = tk.Button(top, text="更新词库", font=("Microsoft YaHei UI", 14, "bold"),
                             width=12, command=self.update)
        self.btn.pack(side="left")
        side = tk.Frame(top)
        side.pack(side="right")
        tk.Button(side, text="订阅列表…", font=font, command=self.edit_config).pack(fill="x")
        tk.Button(side, text="撤销上次更新", font=font, command=self.restore).pack(fill="x", pady=(4, 0))

        self.out = scrolledtext.ScrolledText(root, font=font, height=14, state="disabled")
        self.out.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        last = core.load_state().get("last_run")
        self.log(f"上次更新：{last}" if last else "还没有更新过。点“更新词库”开始。")

    def log(self, msg: str):
        def put():
            self.out.configure(state="normal")
            self.out.insert("end", msg + "\n")
            self.out.see("end")
            self.out.configure(state="disabled")
        self.root.after(0, put)

    def _bg(self, fn):
        self.btn.configure(state="disabled")

        def work():
            try:
                fn()
            except Exception as e:  # 把错误显示给用户，而不是静默退出
                self.log(f"出错：{e}")
            finally:
                self.root.after(0, lambda: self.btn.configure(state="normal"))
        threading.Thread(target=work, daemon=True).start()

    def update(self):
        self._bg(lambda: core.run(self.log))

    def restore(self):
        if messagebox.askyesno("撤销", "把微软拼音词库恢复到最近一次更新之前的状态？"):
            self._bg(lambda: core.restore_latest(self.log))

    def edit_config(self):
        core.load_config()
        os.startfile(core.CONFIG)
        self.log("订阅列表在 config.json 里，改完保存后再点“更新词库”。"
                 "词库 id 和名字可以在 pinyin.sogou.com/dict 的词库详情页网址里找到。")


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
