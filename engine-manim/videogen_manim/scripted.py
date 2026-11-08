"""Cảnh vẽ bằng code: Đạo diễn AI viết code ManimGL (phương trình, đồ thị, hình học...) cho cảnh thay vì ghép ảnh.

Code của AI là thân hàm construct(self). Nó chạy trong tiến trình con (code_scene.py): không có biến môi trường của
engine (API key), có giới hạn thời gian, chỉ import được manimlib/numpy/math...; validate() chặn trước các cú pháp nguy
hiểm (import khác, open/exec/eval, thuộc tính bắt đầu bằng "_"). Đây là lớp bảo vệ cho code do LLM viết, không phải
sandbox tuyệt đối. numba (njit/prange) được import để tính ảnh từng điểm ảnh đủ nhanh, hiện bằng PixelImage.

- run_code(..., out=None): chạy thử (không vẽ) để Đạo diễn AI biết code lỗi gì, hoạt ảnh dài bao lâu.
- render_code_scenes(): lúc dựng, mỗi cảnh có code thành một clip đúng thời lượng giọng đọc; builder dùng clip đó làm
  hình nền của cảnh (phụ đề, nhãn, sticker, âm thanh vẫn như cảnh thường). Code lỗi thì cảnh giữ ảnh như cũ.
"""
import ast
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

SCRIPT = Path(__file__).with_name("code_scene.py")
SHORT_SIDE = 8.0  # như code_scene.SHORT_SIDE
MAX_CODE_CHARS = 12000
CHECK_TIMEOUT = 120  # lần đầu dùng Tex, LaTeX biên dịch chậm
VERSION = 1  # tăng khi đổi cách dựng clip: clip cũ trong cache không dùng lại
BACKGROUND = "#0E1116"
ALLOWED_IMPORTS = {"manimlib", "numpy", "math", "random", "itertools", "functools", "colorsys", "fractions", "decimal",
                   "cmath", "statistics", "numba"}
BANNED_NAMES = {"open", "exec", "eval", "compile", "input", "breakpoint", "globals", "locals", "vars", "getattr",
                "setattr", "delattr", "exit", "quit", "help", "memoryview", "__import__", "__builtins__", "os", "sys",
                "subprocess", "shutil", "socket", "importlib", "Path"}
# Thuộc tính đọc/ghi file hay chạy lệnh (numpy, os...) và phần nội bộ của Scene
BANNED_ATTRS = {"system", "popen", "fromfile", "tofile", "load", "save", "savez", "savez_compressed", "savetxt",
                "loadtxt", "genfromtxt", "memmap", "ctypeslib", "file_writer", "window", "write_text",
                "read_text", "write_bytes", "read_bytes", "unlink"}
# Video câm (Style.no_text): không có chữ nào trên hình, kể cả chữ, công thức và con số trong cảnh code
TEXT_NAMES = {"Text", "MarkupText", "Code", "Tex", "MathTex", "TexText", "OldTex", "OldTexText", "SingleStringTex",
              "StringMobject", "BulletedList", "TexTextFromPresetString", "Title", "BraceLabel", "BraceText",
              "DecimalNumber", "Integer", "Matrix", "DecimalMatrix", "IntegerMatrix", "TexMatrix", "Textbox"}
TEXT_ATTRS = {"add_axis_labels", "add_braces_and_labels", "add_coordinate_labels", "add_label", "add_numbers",
              "get_axis_label", "get_axis_labels", "get_bottom_braces_and_labels", "get_graph_label", "get_number_mobject",
              "get_side_braces_and_labels", "get_subdivision_braces_and_labels", "get_top_braces_and_labels",
              "get_x_axis_label", "get_y_axis_label", "include_numbers"}
# Biến môi trường tiến trình con cần (OpenGL, font, LaTeX); không truyền API key của engine
PASS_ENV = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "LC_CTYPE", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR",
            "XDG_CACHE_HOME", "XDG_DATA_DIRS", "FONTCONFIG_PATH", "FONTCONFIG_FILE", "PYTHONUSERBASE", "TEXMFHOME",
            "TEXMFVAR", "TEXINPUTS", "TMPDIR", "SYSTEMROOT", "LIBGL_ALWAYS_SOFTWARE", "MESA_GL_VERSION_OVERRIDE")


@lru_cache(maxsize=1)
def numba_available() -> bool:
    """Code của AI import numba được không (chỉ xem đã cài, không nạp numba vào tiến trình này)."""
    return importlib.util.find_spec("numba") is not None


@lru_cache(maxsize=1)
def tex_available() -> bool:
    """Tex/TexText của ManimGL dùng được không (cần latex, dvisvgm và các gói standalone, preview, amsmath)."""
    if not (shutil.which("latex") and shutil.which("dvisvgm")):
        return False
    return bool(run_code("self.add(Tex(r'x^2'))", (640, 360), 0.1, []).get("ok"))


def frame_units(size: tuple[int, int]) -> tuple[float, float]:
    """(rộng, cao) của khung tính bằng đơn vị Manim: cạnh ngắn = 8."""
    w, h = size
    unit = SHORT_SIDE / min(w, h)
    return w * unit, h * unit


def safe_area(size: tuple[int, int], subtitles: bool) -> tuple[float, float]:
    """(y dưới, y trên) của vùng nên đặt nội dung: chừa chỗ phụ đề ở dưới và nhãn cảnh ở trên."""
    _, h = frame_units(size)
    return round(-h / 2 + h * (0.24 if subtitles else 0.06), 2), round(h / 2 - h * 0.12, 2)


def validate(code: str, no_text: bool = False) -> list[str]:
    """Lỗi cú pháp / phần không được dùng trong code của AI (rỗng = được chạy). no_text: video câm, cấm cả chữ/số."""
    if len(code) > MAX_CODE_CHARS:
        return [f"code dài {len(code)} ký tự, tối đa {MAX_CODE_CHARS}: viết gọn lại"]
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError as e:
        return [f"lỗi cú pháp dòng {e.lineno}: {e.msg}"]
    errors: list[str] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", "?")
        if isinstance(node, ast.Import):
            bad = [a.name for a in node.names if a.name.split(".")[0] not in ALLOWED_IMPORTS
                   or (a.name.startswith("numba.") and a.name != "numba")]
            if bad:
                errors.append(f"dòng {line}: không được import {', '.join(bad)}")
        elif isinstance(node, ast.ImportFrom):
            if node.level or (node.module or "").split(".")[0] not in ALLOWED_IMPORTS or (
                    (node.module or "").startswith("numba.")):
                errors.append(f"dòng {line}: không được import từ '{node.module}' (mọi tên của manimlib đã có sẵn; "
                              f"numba chỉ import thẳng: from numba import njit, prange)")
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            errors.append(f"dòng {line}: không được dùng '{node.id}'")
        elif isinstance(node, ast.Attribute) and (node.attr.startswith("_") or node.attr in BANNED_ATTRS):
            errors.append(f"dòng {line}: không được dùng thuộc tính '.{node.attr}'")
        elif isinstance(node, (ast.ClassDef,)) and any(
                isinstance(b, ast.Name) and b.id.endswith("Scene") for b in node.bases):
            errors.append(f"dòng {line}: không viết class Scene, chỉ viết thân hàm construct(self)")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            errors.append(f"dòng {line}: không dùng global/nonlocal")
        if no_text:
            # include_numbers có thể là tham số (NumberLine(include_numbers=True)) hoặc khóa của axis_config
            name = (node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute)
                    else node.arg if isinstance(node, ast.keyword) else node.value if isinstance(node, ast.Constant) else None)
            if name in TEXT_NAMES or name in TEXT_ATTRS:
                errors.append(f"dòng {line}: video câm không có chữ/số trên hình, không dùng '{name}'")
    return list(dict.fromkeys(errors))[:8]


def _env() -> dict:
    env = {k: os.environ[k] for k in PASS_ENV if k in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_code(code: str, size: tuple[int, int], duration: float, lines: list[tuple[float, float, str]],
             out: Path | None = None, fps: int = 30, safe: tuple[float, float] = (0.0, 0.0),
             ffmpeg: str | None = None, timeout: float | None = None, no_text: bool = False) -> dict:
    """Chạy code của một cảnh trong tiến trình con. out=None: chạy thử. Trả về {"ok", "error"?, "seconds", "cut"?}."""
    errors = validate(code, no_text)
    if errors:
        return {"ok": False, "error": "; ".join(errors)}
    with tempfile.TemporaryDirectory(prefix="videogen-manim-") as tmp:
        job_path, result_path = Path(tmp) / "job.json", Path(tmp) / "result.json"
        job_path.write_text(json.dumps({
            "code": code, "size": list(size), "fps": fps, "duration": duration,
            "lines": [{"start": s, "end": e, "text": t} for s, e, t in lines],
            "out": str(out) if out else None, "result": str(result_path), "ffmpeg": ffmpeg, "background": BACKGROUND,
            "safe_bottom": safe[0], "safe_top": safe[1],
        }, ensure_ascii=False), encoding="utf-8")
        # Cảnh vẽ từng điểm ảnh (PixelImage) tốn thời gian theo số điểm ảnh: khung lớn hơn 720p được cộng thêm thời gian
        heavy = max(1.0, size[0] * size[1] / (1280 * 720))
        limit = timeout or (CHECK_TIMEOUT if out is None else max(240.0, duration * 25)) * heavy
        try:
            proc = subprocess.run([sys.executable, str(SCRIPT), str(job_path)], cwd=tmp, env=_env(),
                                  capture_output=True, text=True, timeout=limit)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"chạy quá {limit:.0f} giây (vòng lặp vô hạn hoặc quá nặng?)"}
        if not result_path.exists():
            tail = " ".join((proc.stderr or proc.stdout or "").split())[-400:]
            return {"ok": False, "error": f"tiến trình Manim dừng bất thường (mã {proc.returncode}): {tail}"}
        return json.loads(result_path.read_text(encoding="utf-8"))


def _key(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, ensure_ascii=False, default=str).encode()).hexdigest()[:12]


def render_code_scenes(scenes: list, durations: list[float], size: tuple[int, int], fps: int, out_dir: Path,
                       safe: tuple[float, float], ffmpeg: str | None = None, workers: int = 2,
                       no_text: bool = False) -> dict[int, Path]:
    """Clip của các cảnh có code (index -> file mp4). Cảnh code lỗi (hay có chữ khi no_text) không có trong kết quả (giữ
    ảnh như cũ)."""
    jobs = [i for i, sc in enumerate(scenes) if getattr(sc, "code", None)]
    if not jobs:
        return {}
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"      Dựng {len(jobs)} cảnh bằng code ManimGL ...", flush=True)

    def one(i: int) -> tuple[int, Path | None]:
        sc = scenes[i]
        # Thêm nửa giây: cảnh sau hòa vào khi cảnh này vẫn đang chạy nốt
        duration = durations[i] + 0.5
        lines = [tuple(b) for b in sc.beats]
        out = out_dir / f"scene_{i + 1:02d}_{_key(VERSION, sc.code, size, fps, round(duration, 2), lines, safe, no_text)}.mp4"
        if out.exists():
            return i, out
        partial = out.with_suffix(".part.mp4")
        result = run_code(sc.code, size, duration, lines, partial, fps, safe, ffmpeg, no_text=no_text)
        if not result.get("ok") or not partial.exists():
            partial.unlink(missing_ok=True)
            print(f"      ⚠️  Cảnh {i + 1}: code ManimGL lỗi, dùng hình thường — {result.get('error', '?')}", flush=True)
            return i, None
        partial.replace(out)
        note = " (hoạt ảnh dài hơn cảnh, phần cuối bị cắt)" if result.get("cut") else ""
        print(f"      ✓ Cảnh {i + 1}: hoạt ảnh code {result.get('seconds', 0):.1f}s / cảnh {durations[i]:.1f}s{note}", flush=True)
        return i, out

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return {i: path for i, path in pool.map(one, jobs) if path}
