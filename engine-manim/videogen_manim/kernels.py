"""Kernel numba chạy trên từng khung hình (điểm ảnh). Chỉ nạp được khi đã cài numba: import qua grading.py, nơi bắt lỗi
import và quay về Pillow.

Phép tính khớp từng bit với Pillow (ImageEnhance, Image.point, convert("L")) để bật/tắt numba không đổi hình ra:
- chuyển xám: L = (R*19595 + G*38470 + B*7471 + 0x8000) >> 16, như Convert.c;
- ImageEnhance.X(img).enhance(f) = Image.blend(degenerate, img, f) với f kiểu float32, nội suy cắt phần thập phân,
  ngoại suy (f > 1) kẹp vào 0..255, như Blend.c;
- độ tương phản lấy trung bình độ xám của ảnh đã qua bước bão hòa, làm tròn kiểu int(mean + 0.5), như ImageStat.
Blend chỉ có 256 x 256 kết quả khác nhau nên tính sẵn thành bảng tra bằng chính hàm `_blend`, không tính float từng điểm.
"""
import numba
import numpy as np
from numba import njit, prange


def _jit(**options):
    """njit có cache ra đĩa (lần sau nạp mã đã biên dịch thay vì biên dịch lại ~2 giây). Thư mục mã và thư mục cache của
    người dùng đều không ghi được (vd bản cài chỉ đọc) thì numba báo lỗi lúc khai báo: dùng không cache."""
    def wrap(fn):
        try:
            return njit(cache=True, **options)(fn)
        except RuntimeError:
            return njit(**options)(fn)
    return wrap


@_jit(inline="always")
def _gray(r, g, b):
    return (r * 19595 + g * 38470 + b * 7471 + 0x8000) >> 16


@_jit(inline="always")
def _blend(lo, hi, alpha):
    """Image.blend(lo, hi, alpha) cho một điểm (alpha là float32), tính bằng float32 như Pillow."""
    out = numba.float32(lo) + alpha * numba.float32(hi - lo)
    if 0.0 <= alpha <= 1.0:
        return min(max(int(out), 0), 255)
    return 0 if out <= 0.0 else 255 if out >= 255.0 else int(out)


@_jit()
def saturation_table(alpha):
    """Bảng 256 x 256: [xám << 8 | kênh] -> kênh sau ImageEnhance.Color(...).enhance(alpha)."""
    out = np.empty(256 * 256, np.uint8)
    for gray in range(256):
        for c in range(256):
            out[gray << 8 | c] = _blend(gray, c, alpha)
    return out


@_jit(parallel=True, nogil=True)
def grade_rgba(src, dst, lut, sat_table, contrast, mono, row_sums, contrast_table):
    """Bộ lọc màu của videogen.effects (GradeSpec) cho khung RGBA (h, w, 4) uint8: src -> dst, alpha đặt 255.

    lut: bảng tra 768 phần tử (đỏ, lục, lam nối nhau) hoặc mảng rỗng (không tra); sat_table: saturation_table() hoặc mảng
    rỗng (không đổi bão hòa); contrast: float32, 1.0 là bỏ qua; mono: chuyển xám trước (bộ lọc "bw"); row_sums (int64, dài
    h) và contrast_table (uint8, dài 256) là bộ đệm tính độ tương phản.
    """
    h, w = src.shape[0], src.shape[1]
    use_lut, use_sat = lut.shape[0] == 768, sat_table.shape[0] == 65536
    use_contrast = contrast != numba.float32(1.0)
    for y in prange(h):
        total = 0
        for x in range(w):
            r, g, b = int(src[y, x, 0]), int(src[y, x, 1]), int(src[y, x, 2])
            if mono:
                r = g = b = _gray(r, g, b)
            else:
                if use_lut:
                    r, g, b = int(lut[r]), int(lut[256 + g]), int(lut[512 + b])
                if use_sat:
                    gray = _gray(r, g, b) << 8
                    r, g, b = int(sat_table[gray | r]), int(sat_table[gray | g]), int(sat_table[gray | b])
            dst[y, x, 0], dst[y, x, 1], dst[y, x, 2], dst[y, x, 3] = r, g, b, 255
            if use_contrast:
                total += _gray(r, g, b)
        row_sums[y] = total
    if not use_contrast:
        return
    mean = int(float(row_sums.sum()) / float(h * w) + 0.5)
    for v in range(256):
        contrast_table[v] = _blend(mean, v, contrast)
    for y in prange(h):
        for x in range(w):
            for c in range(3):
                dst[y, x, c] = contrast_table[dst[y, x, c]]
