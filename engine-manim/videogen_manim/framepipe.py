"""Đẩy khung hình đã vẽ từ OpenGL sang ffmpeg mà GPU, CPU và đường ống không chờ nhau.

Cách cũ: mỗi khung `camera.get_raw_fbo_data()` đọc đồng bộ (chờ GPU vẽ xong rồi chép về) rồi ghi vào stdin của ffmpeg, cả
hai trên luồng dựng, trước khi dựng khung kế: chừng 5 ms + 3 ms mỗi khung 720p mà luồng dựng không làm được gì khác. Ở đây:
- đọc không đồng bộ qua PBO: lệnh đọc khung n chỉ được xếp vào hàng đợi của GPU, luồng dựng chuyển sang dựng khung n+1
  rồi mới lấy dữ liệu khung n (lệnh GL vẫn chạy đúng thứ tự nên khung n là hình đúng lúc đó);
- ghi vào ffmpeg ở luồng riêng (write nhả GIL), hàng đợi có giới hạn để không ngốn RAM khi ffmpeg chậm hơn.
Byte gửi cho ffmpeg giống hệt cách cũ. VIDEOGEN_ASYNC_FRAMES=0 quay về cách cũ (đồng bộ, một luồng).

Chạy được cả như module của gói videogen_manim lẫn khi code_scene.py (tiến trình con, không import gói) import trực tiếp,
nên không import gì ngoài thư viện chuẩn.
"""
import os
import queue
import subprocess
import threading
from collections import deque

PBOS = 3  # số bộ đệm đọc xoay vòng: khung n được lấy sau khi lệnh đọc của khung n + PBOS - 1 đã vào hàng đợi
QUEUED = 4  # số khung chờ ghi vào ffmpeg tối đa


class FrameSink:
    """ffmpeg nhận khung RGBA thô qua stdin; `push(camera)` sau mỗi lần vẽ xong một khung, `close()` ở cuối."""

    def __init__(self, cmd: list[str], camera) -> None:
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        self.error: BaseException | None = None
        self.buffers: list = []  # PBO xoay vòng; rỗng: đọc đồng bộ
        self.pending: deque[int] = deque()  # bộ đệm của các khung đã xếp lệnh đọc nhưng chưa lấy, cũ nhất ở đầu
        self.issued = 0
        self.queue: queue.Queue | None = None
        self.thread: threading.Thread | None = None
        if os.getenv("VIDEOGEN_ASYNC_FRAMES", "1").strip().lower() in ("0", "off", "false", "no"):
            return
        self.queue = queue.Queue(maxsize=QUEUED)
        self.thread = threading.Thread(target=self._drain, name="ffmpeg-writer", daemon=True)
        self.thread.start()
        try:
            size = camera.draw_fbo.width * camera.draw_fbo.height * camera.n_channels
            self.buffers = [camera.ctx.buffer(reserve=size) for _ in range(PBOS)]
        except Exception:  # noqa: BLE001 — không tạo được PBO: vẫn ghi bằng luồng riêng, đọc đồng bộ
            self.buffers = []

    def _drain(self) -> None:
        try:
            while (data := self.queue.get()) is not None:
                self.proc.stdin.write(data)
        except BaseException as e:  # noqa: BLE001 — ffmpeg chết giữa chừng (BrokenPipe...): báo ở lần push/close sau
            self.error = e
            while self.queue.get() is not None:  # nhận nốt để luồng dựng không kẹt ở queue.put
                pass

    def _send(self, data: bytes) -> None:
        if self.error:
            raise self.error
        if self.queue is None:
            self.proc.stdin.write(data)
        else:
            self.queue.put(data)

    def _issue(self, camera) -> bool:
        """Xếp lệnh đọc khung vừa vẽ vào PBO kế tiếp. False: không làm được."""
        slot = self.issued % len(self.buffers)
        try:
            camera.blit(camera.fbo, camera.draw_fbo)  # như Camera.get_raw_fbo_data
            camera.draw_fbo.read_into(self.buffers[slot], viewport=camera.draw_fbo.viewport, components=camera.n_channels)
        except Exception:  # noqa: BLE001
            return False
        self.pending.append(slot)
        self.issued += 1
        return True

    def _flush(self) -> None:
        while self.pending:
            self._send(self.buffers[self.pending.popleft()].read())

    def push(self, camera) -> None:
        if self.buffers:
            if self._issue(camera):
                if len(self.pending) >= len(self.buffers):
                    self._send(self.buffers[self.pending.popleft()].read())
                return
            self._flush()  # PBO không dùng được: gửi nốt các khung đã xếp lệnh (đúng thứ tự) rồi đọc đồng bộ từ giờ
            self.release()
        self._send(camera.get_raw_fbo_data())

    def release(self) -> None:
        for buffer in self.buffers:
            try:
                buffer.release()
            except Exception:  # noqa: BLE001
                pass
        self.buffers = []

    def close(self) -> int:
        """Gửi nốt các khung còn lại, đóng stdin, chờ ffmpeg. Trả về mã thoát (khác 0: lỗi, kể cả ghi vào ffmpeg lỗi);
        không ném lỗi để không che lỗi gốc khi gọi trong finally."""
        try:
            self._flush()
        except Exception:  # noqa: BLE001
            pass
        if self.thread:
            self.queue.put(None)
            self.thread.join()
        self.release()
        try:
            self.proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        code = self.proc.wait()
        return code or (1 if self.error else 0)
