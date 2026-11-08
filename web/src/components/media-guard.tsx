"use client";

import { usePathname } from "next/navigation";
import { useEffect } from "react";

/** Sự kiện yêu cầu mọi nguồn phát (kể cả giọng nghe thử không nằm trong DOM) dừng lại. */
export const PAUSE_MEDIA_EVENT = "videogen:pause-media";

/** Báo các trình phát khác dừng lại khi một nguồn mới bắt đầu phát (mỗi lúc chỉ một tiếng). */
export function pauseOtherMedia(except?: HTMLMediaElement | null) {
  window.dispatchEvent(new CustomEvent(PAUSE_MEDIA_EVENT, { detail: except ?? null }));
}

const VISIBLE_RATIO = 0.25; // video còn hiện ít hơn 25% thì coi như đã thu nhỏ/cuộn khỏi màn hình
const WATCH_MS = 500; // chu kỳ kiểm tra trang còn được vẽ không (chỉ làm việc khi có gì đang phát)
const FRAME_STALL_MS = 500; // khung hình đến trễ hơn mức này thì trang không còn được vẽ (bình thường chỉ vài chục ms)

function inPictureInPicture(el: HTMLMediaElement) {
  return typeof document !== "undefined" && document.pictureInPictureElement === el;
}

function inFullscreen(el: HTMLMediaElement) {
  const fs = document.fullscreenElement;
  return !!fs && (fs === el || fs.contains(el));
}

/**
 * Không để video/audio tiếp tục kêu khi người dùng không còn xem:
 * - thu nhỏ cửa sổ / chuyển tab (trang bị ẩn),
 * - khung trình duyệt bị ẩn hoặc cửa sổ bị che mà trang vẫn báo "visible": lúc đó trang không còn được vẽ nên khung hình
 *   (requestAnimationFrame) đến rất chậm hoặc không đến,
 * - cuộn hoặc thu nhỏ khiến video gần như khuất khỏi màn hình, khung chứa bị ẩn (display: none), kể cả khi video đang khuất
 *   mà bị bật lại (Space khi player còn focus, phím media),
 * - chuyển trang, đóng hộp thoại (phần tử bị gỡ khỏi trang),
 * - một nguồn khác bắt đầu phát (mỗi lúc chỉ một tiếng).
 * Video đang ở chế độ hình-trong-hình (PiP) hoặc toàn màn hình là người dùng chủ động xem nên được giữ nguyên.
 */
export function MediaGuard() {
  const pathname = usePathname();

  useEffect(() => {
    const all = () => Array.from(document.querySelectorAll<HTMLMediaElement>("video, audio"));
    const pause = (el: HTMLMediaElement) => {
      if (!el.paused && !inPictureInPicture(el) && !inFullscreen(el)) el.pause();
    };

    const onPauseRequest = (e: Event) => {
      const except = (e as CustomEvent<HTMLMediaElement | null>).detail;
      all().forEach((el) => el !== except && pause(el));
    };

    const onVisibility = () => {
      if (document.visibilityState === "hidden") pauseOtherMedia();
    };

    // Mức hiển thị gần nhất của từng player; chưa có thì coi như đang hiện
    const visible = new WeakMap<HTMLMediaElement, boolean>();

    // "play" không nổi bọt nhưng bắt được ở pha capture
    const onPlay = (e: Event) => {
      const el = e.target;
      if (!(el instanceof HTMLMediaElement)) return;
      // IntersectionObserver chỉ báo khi mức hiển thị đổi, nên video đã khuất mà được bật lại (phím Space khi player còn focus,
      // phím media, nút tai nghe...) phải dừng ngay tại đây
      if (visible.get(el) === false) return pause(el);
      pauseOtherMedia(el);
    };

    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const el = entry.target as HTMLMediaElement;
          const shown = entry.isIntersecting && entry.intersectionRatio >= VISIBLE_RATIO;
          visible.set(el, shown);
          if (!shown) pause(el);
        }
      },
      { threshold: [0, VISIBLE_RATIO] },
    );
    const watched = new Set<HTMLMediaElement>();
    const sync = () => {
      for (const el of all()) {
        if (!watched.has(el)) {
          watched.add(el);
          observer.observe(el);
        }
      }
      for (const el of watched) {
        if (!el.isConnected) {
          // Phần tử bị gỡ (đóng hộp thoại, chuyển trang) mà vẫn còn phát: dừng hẳn
          if (!el.paused) el.pause();
          observer.unobserve(el);
          watched.delete(el);
        }
      }
    };
    const mutations = new MutationObserver(sync);
    mutations.observe(document.body, { childList: true, subtree: true });
    sync();

    // Khi có gì đang phát, mỗi lượt xin một khung hình; trễ quá FRAME_STALL_MS thì trang đang không hiện ra, dừng hết
    let frameAskedAt = 0; // 0 = chưa có khung hình nào đang chờ
    let lastTick = performance.now();
    const stalled = () => {
      frameAskedAt = 0;
      pauseOtherMedia();
    };
    const watchdog = window.setInterval(() => {
      const now = performance.now();
      const timerLagged = now - lastTick > WATCH_MS * 3; // chính timer bị trễ (luồng chính bận) thì không đổ cho việc ngừng vẽ
      lastTick = now;
      if (timerLagged || !all().some((el) => !el.paused)) {
        frameAskedAt = 0;
        return;
      }
      if (frameAskedAt) {
        if (now - frameAskedAt > FRAME_STALL_MS) stalled();
        return;
      }
      frameAskedAt = now;
      requestAnimationFrame(() => {
        if (frameAskedAt && performance.now() - frameAskedAt > FRAME_STALL_MS) stalled();
        frameAskedAt = 0;
      });
    }, WATCH_MS);

    window.addEventListener(PAUSE_MEDIA_EVENT, onPauseRequest);
    document.addEventListener("visibilitychange", onVisibility);
    document.addEventListener("play", onPlay, true);
    window.addEventListener("pagehide", onVisibility);
    return () => {
      window.clearInterval(watchdog);
      window.removeEventListener(PAUSE_MEDIA_EVENT, onPauseRequest);
      document.removeEventListener("visibilitychange", onVisibility);
      document.removeEventListener("play", onPlay, true);
      window.removeEventListener("pagehide", onVisibility);
      mutations.disconnect();
      observer.disconnect();
    };
  }, []);

  // Chuyển trang: dừng mọi thứ đang phát của trang cũ
  useEffect(() => {
    pauseOtherMedia();
  }, [pathname]);

  return null;
}
