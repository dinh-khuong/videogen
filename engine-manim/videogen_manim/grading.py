"""Bộ lọc màu cho từng khung hình của clip video (và clip cảnh vẽ bằng code) bằng kernel numba.

Cách cũ (Pillow: convert RGB, point, hai lần ImageEnhance, convert RGBA, tobytes) tốn chừng 20-40 ms mỗi khung 720p, đủ
để chiếm gần nửa thời gian dựng khi video có bộ lọc màu. Kernel numba gộp cả chuỗi thành hai lượt duyệt điểm ảnh chạy song
song trên nhiều nhân, ghi thẳng vào bộ đệm dùng lại, cho ra đúng từng byte như Pillow (xem kernels.py).

Không cài numba (hoặc numba lỗi, hoặc đặt VIDEOGEN_NUMBA=0) thì `frame_grade` trả về None và VideoMobject vẫn dùng hàm
Pillow như trước; chỉ chậm hơn, hình giống hệt.
"""
import os
from functools import lru_cache

import numpy as np

# Số luồng tối đa của kernel: ffmpeg (x264) đang chiếm phần còn lại của máy, thêm luồng chỉ tranh nhau với nó
THREADS = int(os.getenv("VIDEOGEN_NUMBA_THREADS") or 2)


@lru_cache(maxsize=1)
def _kernels():
    """Module kernels (nạp numba, chừng nửa giây) hoặc None. Chỉ nạp khi có khung cần lọc màu."""
    if os.getenv("VIDEOGEN_NUMBA", "1").strip().lower() in ("0", "off", "false", "no"):
        return None
    try:
        import numba

        from . import kernels
    except ModuleNotFoundError:
        return None
    except Exception as e:  # noqa: BLE001 — numba cài nhưng không chạy được (vd lệch phiên bản numpy): dùng Pillow
        print(f"      ⚠️  Không nạp được numba ({type(e).__name__}: {e}), lọc màu bằng Pillow", flush=True)
        return None
    numba.set_num_threads(max(1, min(THREADS, numba.config.NUMBA_NUM_THREADS)))
    return kernels


class FrameGrade:
    """Lọc màu khung RGBA kích thước cố định. Kết quả là mảng (h, w, 4) uint8 nằm trong bộ đệm của đối tượng: ghi đè ở
    lần gọi sau, nên dùng xong (ghi vào texture, lưu ảnh) trước khi lọc khung kế tiếp."""

    def __init__(self, kernels, spec, size: tuple[int, int]) -> None:
        w, h = size
        self.kernels, self.shape = kernels, (h, w, 4)
        luts = spec.luts
        self.lut = np.array(luts[0] + luts[1] + luts[2], dtype=np.uint8) if luts else np.empty(0, dtype=np.uint8)
        self.saturation = (kernels.saturation_table(np.float32(spec.saturation)) if spec.saturation != 1.0 and not spec.mono
                           else np.empty(0, dtype=np.uint8))
        self.contrast, self.mono = np.float32(spec.contrast), spec.mono
        self.out = np.empty(self.shape, dtype=np.uint8)
        self.row_sums = np.empty(h, dtype=np.int64)
        self.contrast_table = np.empty(256, dtype=np.uint8)
        self(bytes(w * h * 4))  # biên dịch/nạp mã đã cache ngay đây, không để khựng giữa chừng lúc dựng

    def __call__(self, data: bytes) -> np.ndarray:
        src = np.frombuffer(data, dtype=np.uint8).reshape(self.shape)
        self.kernels.grade_rgba(src, self.out, self.lut, self.saturation, self.contrast, self.mono, self.row_sums,
                                self.contrast_table)
        return self.out


def frame_grade(grade, size: tuple[int, int]) -> FrameGrade | None:
    """Bản numba của bộ lọc màu `grade` (hàm Pillow của videogen.effects.color_filter) cho khung `size`; None nếu không
    dùng được (không có numba, bộ lọc không có GradeSpec): khi đó lọc bằng chính hàm Pillow."""
    spec = getattr(grade, "spec", None)
    kernels = _kernels() if spec is not None else None
    return FrameGrade(kernels, spec, size) if kernels else None
