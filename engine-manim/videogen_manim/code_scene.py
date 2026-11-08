"""Chạy code ManimGL do Đạo diễn AI viết cho một cảnh, trong tiến trình riêng (videogen_manim.scripted gọi tới).

    python code_scene.py job.json

job.json: {"code", "size": [w, h], "fps", "duration", "lines": [{"start", "end", "text"}], "out": file mp4 hoặc null,
"result": file json kết quả, "ffmpeg", "background"}. out = null: chỉ chạy thử (bỏ qua vẽ khung hình) để bắt lỗi và đo
thời lượng hoạt ảnh. Kết quả ghi ra "result": {"ok", "error", "seconds"}.

Chạy như script (không import gói videogen_manim) để tiến trình con chỉ nạp manimlib. Code của AI chỉ thấy các tên của
manimlib, numpy, math, random và vài hằng số của cảnh; builtins bị cắt bớt (không open/exec/eval, import chỉ trong danh
sách cho phép). Kiểm tra cú pháp và các luật này trước khi chạy nằm ở scripted.validate.

Ảnh tính từng điểm ảnh (fractal, mô phỏng, bản đồ nhiệt...): PixelImage hiện mảng numpy đúng độ phân giải video (RES), mỗi
khung đổi bằng set_pixels; numba (njit/prange) dùng được để tính mảng đó đủ nhanh.
"""
import builtins
import itertools
import json
import math
import random
import re
import sys
import textwrap
import traceback
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import numpy as np

import _manim  # noqa: F401  (nạp manimlib trước khi import các lớp của nó)
import manimlib
from framepipe import FrameSink
from manimlib.camera import camera as camera_module
from manimlib.camera import camera_frame as camera_frame_module
from manimlib.config import manim_config
from manimlib.mobject.types.image_mobject import ImageMobject
from manimlib.scene.scene import EndScene, Scene

# Mẫu LaTeX gọn (amsmath, amssymb, xcolor) thay cho mẫu mặc định cần cả chục gói ít máy có
manim_config.tex.template = "basic"

SHORT_SIDE = 8.0  # cạnh ngắn của khung = 8 đơn vị Manim (như FRAME_HEIGHT mặc định của khung 16:9)
FILENAME = "<scene>"
# Module code của AI được import (ngoài các tên có sẵn)
ALLOWED_IMPORTS = {"manimlib", "numpy", "math", "random", "itertools", "functools", "colorsys", "fractions", "decimal",
                   "cmath", "statistics", "numba"}
# numba chỉ lộ ra các tên này (không numba.core, numba.cuda...): bộ biên dịch hàm số, kiểu dữ liệu
NUMBA_NAMES = ("njit", "jit", "prange", "vectorize", "float32", "float64", "int32", "int64", "uint8", "boolean",
               "complex64", "complex128")
BLOCKED_BUILTINS = {"open", "exec", "eval", "compile", "input", "breakpoint", "globals", "locals", "vars", "getattr",
                    "setattr", "delattr", "exit", "quit", "help", "memoryview", "__loader__", "__spec__"}
# Tên manimlib xuất ra nhưng không phải để vẽ (file, cửa sổ, IPython, cache trên đĩa)
HIDDEN_NAMES = {"Path", "PygletWindow", "Timer", "get_ipython", "Cache", "ProgressDisplay", "ExitStack"}
# Tên quen thuộc của Manim Community (AI hay viết nhầm) -> lớp tương ứng của ManimGL
ALIASES = {"Create": "ShowCreation", "MathTex": "Tex", "Circumscribe": "FlashAround", "Unwrite": "Uncreate"}

# Video câm (job["no_text"]): trên hình chỉ có ký hiệu toán (công thức, con số), không chữ giải thích. Lệnh chữ của LaTeX
TEXT_COMMAND = re.compile(r"\\(?:text(?:rm|sf|tt|bf|it|normal|sc|up|md|sl)?|mbox|hbox|vbox|parbox|makebox|fbox|framebox|"
                          r"intertext|shortintertext|verb)(?![a-zA-Z])")
# Phần cú pháp LaTeX chứa chữ nhưng không hiện lên hình: tên môi trường, cột của array, tên màu, tên hàm quen thuộc
FUNCTION_NAMES = ("sgn", "sinc", "erf", "erfc", "sech", "csch", "arsinh", "arcosh", "artanh", "arcsinh", "arccosh", "arctanh",
                  "rank", "span", "grad", "curl", "div", "diag", "softmax", "ReLU", "Var", "Cov")
LATEX_SYNTAX = [re.compile(p) for p in (
    r"\\begin\{(?:array|tabular)\*?\}\{[^}]*\}",
    r"\\(?:begin|end)\{[^}]*\}",
    r"\\(?:text)?color\s*(?:\[[^\]]*\])?\{[^}]*\}",
    r"\\operatorname\*?\{(?:" + "|".join(FUNCTION_NAMES) + r")\}",
    r"\\[a-zA-Z]+\*?",  # tên lệnh: \sin, \alpha, \frac...
)]
WORD = re.compile(r"[^\W\d_]{3,}")  # 3 chữ cái liền trở lên là một từ (x, dx, f(x), \pi r^2 không phải)
# Tên hàm viết thẳng trong Text khi không có LaTeX ("sin(x)", "lim", "log"): ký hiệu toán chứ không phải chữ giải thích
FUNCTION_ABBREVIATIONS = re.compile(r"\b(?:sin|cos|tan|cot|sec|csc|sinh|cosh|tanh|coth|arcsin|arccos|arctan|log|ln|lg|exp|lim|"
                                    r"max|min|sup|inf|det|dim|ker|gcd|lcm|mod|arg|deg|sgn|erf|rank|div|grad|curl|Re|Im)\b")


def formula_words(tex: str) -> list[str]:
    """Chữ lẫn trong công thức LaTeX (rỗng = chỉ có ký hiệu toán): \\text{...} và các từ không có dấu \\ như "area"."""
    if TEXT_COMMAND.search(tex):
        return [m.group(0) for m in TEXT_COMMAND.finditer(tex)]
    for pattern in LATEX_SYNTAX:
        tex = pattern.sub(" ", tex)
    return WORD.findall(tex)


def guard_text() -> None:
    """Video câm: Tex chỉ nhận công thức không chữ; Text chỉ nhận ký hiệu toán/con số (công thức unicode "x² + √2" khi máy không
    có LaTeX, đơn vị của DecimalNumber), không từ nào. Gắn vào chính lớp nên cũng chặn Tex do manimlib tạo (nhãn trục, nhãn
    đồ thị, ngoặc nhọn) và chuỗi AI dựng động."""
    from manimlib.mobject.svg.tex_mobject import Tex
    from manimlib.mobject.svg.text_mobject import Text

    tex_init, text_init = Tex.__init__, Text.__init__

    def tex(self, *tex_strings, **kwargs):
        words = [w for s in tex_strings for w in formula_words(str(s))]
        if words:
            raise ValueError(f"video câm không có chữ trên hình, công thức chỉ có ký hiệu toán: bỏ {', '.join(map(repr, words))} "
                             f"khỏi Tex({tex_strings[0]!r}) (hàm viết \\sin, \\log; chỉ số dùng v_1 thay v_{{max}}, không \\text)")
        tex_init(self, *tex_strings, **kwargs)

    def text(self, text="", *args, **kwargs):
        words = WORD.findall(FUNCTION_ABBREVIATIONS.sub(" ", str(text)))
        if words:
            raise ValueError(f"video câm không có chữ trên hình: bỏ {', '.join(map(repr, words))} khỏi Text({str(text)!r}) "
                             f"(chỉ con số, ký hiệu toán và tên hàm như sin, log)")
        text_init(self, text, *args, **kwargs)

    Tex.__init__, Text.__init__ = tex, text


def clean_tex_svg() -> None:
    """dvisvgm mới + Ghostscript in một dòng cảnh báo lên stdout trước SVG; manimlib đọc SVG từ stdout nên Tex báo ParseError.
    Bỏ phần thừa trước <?xml / <svg."""
    from manimlib.utils import tex_file_writing

    original = tex_file_writing.full_tex_to_svg

    def cleaned(*args, **kwargs):
        svg = original(*args, **kwargs)
        start = svg.find("<?xml") if "<?xml" in svg else svg.find("<svg")
        return svg[start:] if start > 0 else svg

    tex_file_writing.full_tex_to_svg = cleaned


class Line(NamedTuple):
    """Một câu thoại của cảnh: thời điểm bắt đầu/kết thúc (giây từ đầu cảnh) và lời."""
    start: float
    end: float
    text: str


def _numba_module() -> ModuleType:
    """numba thu gọn cho code của AI. Code chạy từ chuỗi (không có file) nên numba không cache được: bỏ cache=True AI hay
    thêm theo thói quen thay vì để nó báo lỗi."""
    import numba

    def no_cache(compiler):
        def wrapper(*args, **kwargs):
            kwargs.pop("cache", None)
            return compiler(*args, **kwargs)
        return wrapper

    module = ModuleType("numba")
    for name in NUMBA_NAMES:
        value = getattr(numba, name)
        setattr(module, name, no_cache(value) if name in ("njit", "jit", "vectorize") else value)
    return module


_numba = None


def _import(name, globals=None, locals=None, fromlist=(), level=0):
    global _numba
    if name == "numba" and not level:
        try:
            _numba = _numba or _numba_module()
        except ImportError:
            raise ImportError("máy dựng chưa cài numba: tính bằng numpy") from None
        return _numba
    if name.startswith("numba.") and not level:
        # Module con numba tự import lúc biên dịch (qua builtins của cảnh, ngay trong lời gọi hàm @njit của AI). Câu import
        # numba.x trong code của AI đã bị scripted.validate chặn từ trước
        return builtins.__import__(name, globals, locals, fromlist, level)
    if level or name.split(".")[0] not in ALLOWED_IMPORTS - {"numba"}:
        raise ImportError(f"không được import '{name}' (chỉ: {', '.join(sorted(ALLOWED_IMPORTS))}; numba chỉ có njit, "
                          f"prange, vectorize, kiểu dữ liệu)")
    return builtins.__import__(name, globals, locals, fromlist, level)


def pixel_array(pixels) -> np.ndarray:
    """Mảng điểm ảnh bất kỳ -> RGBA uint8 (h, w, 4). Số thực coi là 0..1, số nguyên coi là 0..255, (h, w) là ảnh xám."""
    a = np.asarray(pixels)
    if a.dtype.kind == "f":
        a = np.nan_to_num(a) * 255.0 + 0.5
    if a.dtype != np.uint8:
        a = np.clip(a, 0, 255).astype(np.uint8)
    if a.ndim == 2:
        a = a[..., None].repeat(3, axis=2)
    if a.ndim != 3 or a.shape[2] not in (3, 4) or min(a.shape[:2]) < 1 or max(a.shape[:2]) > 4096:
        raise ValueError(f"pixels phải là mảng (h, w), (h, w, 3) hoặc (h, w, 4) cạnh tối đa 4096, đang là {a.shape}")
    if a.shape[2] == 3:
        a = np.concatenate([a, np.full(a.shape[:2] + (1,), 255, np.uint8)], axis=2)
    return np.ascontiguousarray(a)


_pixel_ids = itertools.count()


class PixelImage(ImageMobject):
    """Ảnh vẽ từ mảng numpy (h, w), (h, w, 3) hay (h, w, 4), dòng đầu là hàng trên cùng. Mảng đúng RES (độ phân giải của
    video) và phủ kín khung thì mỗi điểm ảnh của mảng là một điểm ảnh của video: không vỡ hạt như lưới Square.

    PixelImage(pixels) phủ chiều rộng khung (giữ tỉ lệ); width=/height= đặt kích thước (đơn vị Manim). set_pixels(pixels)
    thay nội dung (cùng kích thước mảng): dùng trong add_updater để đổi mỗi khung, đừng tạo PixelImage mới mỗi khung.
    """
    frame_width = 8.0  # đặt lại theo khung của cảnh trong namespace()

    def __init__(self, pixels, width: float | None = None, height: float | None = None, **kwargs) -> None:
        from PIL import Image

        rgba = pixel_array(pixels)
        self.pixel_shape, self.pending = rgba.shape, None
        path = Path.cwd() / f"pixels_{next(_pixel_ids)}.png"  # manimlib nạp texture từ file; tên riêng mỗi ảnh
        Image.fromarray(rgba).save(path)
        super().__init__(str(path), **kwargs)
        if width is not None:
            self.set_width(width)
        elif height is not None:
            self.set_height(height)
        else:
            self.set_width(self.frame_width)

    def set_pixels(self, pixels) -> "PixelImage":
        rgba = pixel_array(pixels)
        if rgba.shape != self.pixel_shape:
            raise ValueError(f"set_pixels: mảng {rgba.shape} khác mảng ban đầu {self.pixel_shape}")
        self.pending = rgba
        self.note_changed_data()  # không thì manimlib dùng lại lớp vẽ đã dựng và không ghi pixel mới vào texture
        return self

    def get_shader_wrapper(self, ctx):
        wrapper = super().get_shader_wrapper(ctx)
        if self.pending is not None and wrapper.textures:
            wrapper.textures[0].write(self.pending)
            self.pending = None
        return wrapper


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
    PixelImage.frame_width = w * unit
    ns.update(
        np=np, math=math, random=random, LINES=lines, DURATION=float(job["duration"]),
        FRAME_W=w * unit, FRAME_H=h * unit, SAFE_TOP=job.get("safe_top", 0.0), SAFE_BOTTOM=job.get("safe_bottom", 0.0),
        RES=(w, h), FPS=int(job.get("fps") or 30), PixelImage=PixelImage, __builtins__=safe, __name__="scene",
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
        self.sink: FrameSink | None = None
        self.check = not job.get("out")
        # Shader của manimgl chuẩn hóa tọa độ theo kích thước khung 16:9 mặc định (FRAME_WIDTH/HEIGHT của camera, FRAME_SHAPE
        # của camera_frame, tính một lần lúc import): đặt theo khung của video này, không thì video dọc bị thu nhỏ và lệch tỉ
        # lệ (hình tròn thành bầu dục). builder.VideoScene chỉ cần đặt chiều rộng vì khung của nó luôn cao 8 đơn vị
        camera_module.FRAME_WIDTH, camera_module.FRAME_HEIGHT = shape
        camera_frame_module.FRAME_SHAPE = shape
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
        if self.skip_animations or not self.sink:
            return
        if self.frames >= self.max_frames:
            raise EndScene()  # hoạt ảnh dài hơn cảnh: phần thừa bị cắt
        self.sink.push(self.camera)
        self.frames += 1

    def render(self) -> None:
        if not self.check:
            w, h = self.job["size"]
            self.sink = FrameSink([
                self.job.get("ffmpeg") or "ffmpeg", "-v", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}", "-r", str(self.fps), "-i", "-",
                "-vf", "vflip", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", str(self.job["out"]),
            ], self.camera)
        try:
            self.run()
        finally:
            if self.sink and self.sink.close():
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
        clean_tex_svg()
        if job.get("no_text"):
            guard_text()
        ns = namespace(job)
        scene = CodeScene(job, compile_body(job["code"], ns))
        scene.render()
        # Hoạt ảnh dài hơn cảnh thì bị cắt khi render (EndScene giữa chừng): body_seconds chưa kịp ghi
        result = {"ok": True, "seconds": round(float(scene.body_seconds if scene.body_seconds is not None else scene.time), 2),
                  "cut": scene.body_seconds is None}
    except BaseException as e:  # noqa: BLE001 — mọi lỗi của code AI đều trả về cho AI sửa
        result = {"ok": False, "error": _error(e)}
    Path(job["result"]).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
