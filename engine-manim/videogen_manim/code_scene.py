"""Chạy code ManimGL do Đạo diễn AI viết cho một cảnh, trong tiến trình riêng (videogen_manim.scripted gọi tới).

    python code_scene.py job.json

job.json: {"code", "size": [w, h], "fps", "duration", "lines": [{"start", "end", "text"}], "out": file mp4 hoặc null,
"result": file json kết quả, "ffmpeg", "background"}. out = null: chỉ chạy thử (bỏ qua vẽ khung hình) để bắt lỗi và đo
thời lượng hoạt ảnh. Kết quả ghi ra "result": {"ok", "error", "seconds"}.

Chạy như script (không import gói videogen_manim) để tiến trình con chỉ nạp manimlib. Code của AI chỉ thấy các tên của
manimlib, numpy, math, random và vài hằng số của cảnh; builtins bị cắt bớt (không open/exec/eval, import chỉ trong danh
sách cho phép). Kiểm tra cú pháp và các luật này trước khi chạy nằm ở scripted.validate.
"""
import builtins
import json
import math
import random
import subprocess
import sys
import textwrap
import traceback
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import numpy as np

import _manim  # noqa: F401  (nạp manimlib trước khi import các lớp của nó)
import manimlib
from manimlib.camera import camera as camera_module
from manimlib.config import manim_config
from manimlib.scene.scene import EndScene, Scene

# Mẫu LaTeX gọn (amsmath, amssymb, xcolor) thay cho mẫu mặc định cần cả chục gói ít máy có
manim_config.tex.template = "basic"

SHORT_SIDE = 8.0  # cạnh ngắn của khung = 8 đơn vị Manim (như FRAME_HEIGHT mặc định của khung 16:9)
FILENAME = "<scene>"
# Module code của AI được import (ngoài các tên có sẵn)
ALLOWED_IMPORTS = {"manimlib", "numpy", "math", "random", "itertools", "functools", "colorsys", "fractions", "decimal",
                   "cmath", "statistics"}
BLOCKED_BUILTINS = {"open", "exec", "eval", "compile", "input", "breakpoint", "globals", "locals", "vars", "getattr",
                    "setattr", "delattr", "exit", "quit", "help", "memoryview", "__loader__", "__spec__"}
# Tên manimlib xuất ra nhưng không phải để vẽ (file, cửa sổ, IPython, cache trên đĩa)
HIDDEN_NAMES = {"Path", "PygletWindow", "Timer", "get_ipython", "Cache", "ProgressDisplay", "ExitStack"}
# Tên quen thuộc của Manim Community (AI hay viết nhầm) -> lớp tương ứng của ManimGL
ALIASES = {"Create": "ShowCreation", "MathTex": "Tex", "Circumscribe": "FlashAround", "Unwrite": "Uncreate"}


class Line(NamedTuple):
    """Một câu thoại của cảnh: thời điểm bắt đầu/kết thúc (giây từ đầu cảnh) và lời."""
    start: float
    end: float
    text: str


def _import(name, globals=None, locals=None, fromlist=(), level=0):
    if level or name.split(".")[0] not in ALLOWED_IMPORTS:
        raise ImportError(f"không được import '{name}' (chỉ: {', '.join(sorted(ALLOWED_IMPORTS))})")
    return builtins.__import__(name, globals, locals, fromlist, level)


def namespace(job: dict) -> dict:
    ns = {k: v for k, v in vars(manimlib).items()
          if not k.startswith("_") and k not in HIDDEN_NAMES and not isinstance(v, ModuleType)}
    for alias, target in ALIASES.items():
        if alias not in ns and target in ns:
            ns[alias] = ns[target]
    w, h = job["size"]
    unit = SHORT_SIDE / min(w, h)
    lines = [Line(float(l["start"]), float(l["end"]), str(l.get("text") or "")) for l in job.get("lines") or []]
    safe = {k: v for k, v in vars(builtins).items() if k not in BLOCKED_BUILTINS}
    safe["__import__"] = _import
    ns.update(
        np=np, math=math, random=random, Line=Line, LINES=lines, DURATION=float(job["duration"]),
        FRAME_W=w * unit, FRAME_H=h * unit, SAFE_TOP=job.get("safe_top", 0.0), SAFE_BOTTOM=job.get("safe_bottom", 0.0),
        __builtins__=safe, __name__="scene",
    )
    random.seed(0)
    np.random.seed(0)
    return ns


def compile_body(code: str, ns: dict):
    """Code của AI là thân hàm construct(self): bọc trong một hàm, dòng 1 của code là dòng 1 trong thông báo lỗi."""
    src = "def __scene__(self):\n" + textwrap.indent(textwrap.dedent(code).strip("\n") or "pass", "    ") + "\n"
    exec(compile(src, FILENAME, "exec"), ns)
    return ns["__scene__"]


class CodeScene(Scene):
    def __init__(self, job: dict, body) -> None:
        self.job, self.body = job, body
        w, h = job["size"]
        unit = SHORT_SIDE / min(w, h)
        shape = (w * unit, h * unit)
        self.fps = int(job.get("fps") or 30)
        self.duration = float(job["duration"])
        self.max_frames = math.ceil(self.duration * self.fps)
        self.frames = 0
        self.body_seconds: float | None = None  # thời lượng hoạt ảnh code của AI (chưa tính phần giữ hình tới hết cảnh)
        self.writer: subprocess.Popen | None = None
        self.check = not job.get("out")
        # Shader của manimgl chuẩn hóa tọa độ theo FRAME_WIDTH: đặt theo khung của video này (như builder.VideoScene)
        camera_module.FRAME_WIDTH = shape[0]
        super().__init__(
            camera_config=dict(resolution=(w, h), fps=self.fps, background_color=job.get("background") or "#0E1116",
                               frame_config=dict(frame_shape=shape)),
            file_writer_config=dict(write_to_movie=False, quiet=True),
            skip_animations=self.check,
        )

    # Đồng bộ với lời đọc

    def wait_until(self, t: float) -> None:
        """Chờ tới giây `t` của cảnh (đã qua thì thôi)."""
        if t > self.time + 1e-3:
            self.wait(t - self.time)

    def sync(self, i: int) -> None:
        """Chờ tới lúc câu thoại thứ i (0 = câu đầu) bắt đầu được đọc."""
        lines = self.job.get("lines") or []
        if 0 <= i < len(lines):
            self.wait_until(float(lines[i]["start"]))

    def construct(self) -> None:
        self.body(self)
        self.body_seconds = self.time
        self.wait_until(self.duration)

    def emit_frame(self) -> None:
        if self.skip_animations or not self.writer:
            return
        if self.frames >= self.max_frames:
            raise EndScene()  # hoạt ảnh dài hơn cảnh: phần thừa bị cắt
        self.writer.stdin.write(self.camera.get_raw_fbo_data())
        self.frames += 1

    def render(self) -> None:
        if not self.check:
            w, h = self.job["size"]
            self.writer = subprocess.Popen([
                self.job.get("ffmpeg") or "ffmpeg", "-v", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}", "-r", str(self.fps), "-i", "-",
                "-vf", "vflip", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", str(self.job["out"]),
            ], stdin=subprocess.PIPE)
        try:
            self.run()
        finally:
            if self.writer:
                self.writer.stdin.close()
                if self.writer.wait():
                    raise RuntimeError("ffmpeg ghi clip lỗi")


def _error(e: BaseException) -> str:
    """Lỗi ngắn gọn cho AI sửa: dòng trong code của nó + loại lỗi."""
    where = [f.lineno - 1 for f in traceback.extract_tb(e.__traceback__) if f.filename == FILENAME]
    if isinstance(e, SyntaxError) and e.filename == FILENAME and e.lineno:
        where = [e.lineno - 1]
    text = f"{type(e).__name__}: {e}"
    return (f"dòng {where[-1]}: " if where else "") + " ".join(text.split())[:600]


def main(path: str) -> None:
    job = json.loads(Path(path).read_text(encoding="utf-8"))
    result: dict = {"ok": False}
    try:
        ns = namespace(job)
        scene = CodeScene(job, compile_body(job["code"], ns))
        scene.render()
        # Hoạt ảnh dài hơn cảnh thì bị cắt khi render (EndScene giữa chừng): body_seconds chưa kịp ghi
        result = {"ok": True, "seconds": round(scene.body_seconds if scene.body_seconds is not None else scene.time, 2),
                  "cut": scene.body_seconds is None}
    except BaseException as e:  # noqa: BLE001 — mọi lỗi của code AI đều trả về cho AI sửa
        result = {"ok": False, "error": _error(e)}
    Path(job["result"]).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
