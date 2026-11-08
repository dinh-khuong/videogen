"""Điều phối: prompt -> kịch bản (DeepSeek) -> ảnh (thư viện / tìm kiếm) -> giọng đọc (edge-tts) -> video."""
import hashlib
import json
import os
import random
import sys
import re
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from itertools import zip_longest
from pathlib import Path

from .cast import VoiceCast, cast_note, is_transition_sound, resolve_transition, speaker_of, voice_rule
from .config import ENGINE_DIR, ConfigError, Settings, load_settings
from .delivery import apply_tuning, assemble, load_line_times, prosody
from .events import Reporter
from .effects import Layer
from .graphics import (
    STICKER_SLOTS, Fonts, cta_layer, make_placeholder, meme_caption_layers, pop_text_layer, render_step_badge,
    resolve_fonts, sticker_layer, title_layers,
)
from .image_search import Credit, ProviderPool, UrlRegistry, fetch_image
from .video_search import VideoProviderPool, fetch_videos
from .llm import LibraryAsset, Script, Step, acted, generate_script, parse_script, pick_assets, short_title
from .probe import VIDEO_EXTS
from .style import Style, language_for, step_label, tagline
from .tts import TtsJob, load_words, provider_of, synthesize_many
from .video_builder import ClipOverlay, Scene, Segment, aspect_size, build_video, split_sizes

OUTPUT_ROOT = Path("output")
IMAGE_STYLES = ("auto", "cover", "frame")
# Cách dựng hình: classic = moviepy + Pillow (video_builder) | manim = ManimGL (engine-manim/videogen_manim)
RENDERERS = ("classic", "manim")
WEB_MEDIA = ("image", "video", "auto")
LIBRARY_MODES = ("off", "auto", "selected")


@dataclass
class Options:
    aspect: str = "16:9"
    resolution: str = "standard"  # xem video_builder.RESOLUTIONS: standard (720p) | full_hd (cạnh ngắn 1080)
    num_steps: int | None = None
    language: str = "tiếng Việt"
    voice: str | None = None
    voice2: str | None = None  # giọng thứ hai: đọc xen kẽ các bước chẵn (như hai người dẫn); bỏ qua khi có voice_cast
    # Dàn giọng: số người nói, chuyển giọng theo cảnh/nhân vật, giọng riêng từng người (None = tự động, cách cũ)
    voice_cast: VoiceCast | None = None
    voice_steady: bool = False  # giữ giọng đều: mọi câu đọc đúng tốc độ/cao độ của người nói, không đổi theo cảm xúc
    # Video câm: mỗi từ của lời bình đổi thành "..." trước khi đưa vào mô hình giọng đọc (xem mute_text, MUTE_VOICE); phụ đề
    # (nếu bật) vẫn là chữ thật. Loại video "mute" luôn bật (xem apply_mute)
    voice_mute: bool = False
    rate: str | None = None
    pitch: str | None = None  # cao độ giọng, vd "+5Hz" (trong trẻo hơn) hoặc "-8Hz" (trầm hơn)
    voice_effect: str = "none"  # hiệu ứng giọng: cute | chipmunk | deep | robot | radio | echo (xem tts.VOICE_EFFECTS)
    # AI được quyền tinh chỉnh cao độ/tốc độ chung của video quanh mức người dùng chọn (Script.voice_tuning)
    ai_voice: bool = False
    video_type: str = "howto"  # howto | listicle | tips | facts | promo | story | mute (video câm toán/khoa học, xem apply_mute)
    tone: str = ""  # giọng văn mong muốn (vd "hài hước, dí dỏm")
    # Phong cách viết: auto | narrator | essay | dialogue (hai nhân vật, giọng chính + giọng phụ) | comedy (xem writing.STYLES)
    writing_style: str = "auto"
    length: str = "medium"  # short | medium | long
    style: Style = field(default_factory=Style)  # nhịp dựng, chuyển cảnh, phụ đề, màu, logo, lời kêu gọi...
    renderer: str = "classic"  # xem RENDERERS: cùng kịch bản, giọng đọc và âm thanh, khác cách dựng hình
    music: Path | None = None
    music_volume: float = 0.12
    script_only: bool = False
    bg_video: Path | None = None  # file hoặc thư mục video nền -> bố cục chia đôi 9:16
    # auto: ảnh thư viện/ảnh tự chọn hiển thị trọn vẹn (frame), ảnh tìm trên mạng phủ kín khung (cover)
    image_style: str = "auto"
    web_images: bool = True  # cho phép tìm ảnh/clip trên mạng khi bước không có asset thư viện
    # Loại nội dung tìm trên mạng: image | video (clip, thiếu thì dùng ảnh) | auto (LLM chọn cho từng bước)
    web_media: str = "image"
    # Công cụ tìm ảnh ưu tiên: auto (thứ tự IMAGE_PROVIDERS) | duckduckgo | google | brave | serper | pexels | pixabay
    search_engine: str = "auto"
    clips_per_step: int = 3  # số clip mạng ghép nối tiếp trong một bước dùng video
    # Tần suất đổi hình: cứ chừng này giây đổi sang ảnh/clip mới (0 = tự động, theo clips_per_step / AI quyết định).
    # Không thể nhanh hơn thời lượng tối thiểu của một đoạn hình theo nhịp dựng (style.PACING[...].min_segment).
    visual_interval: float = 0.0
    # Số ảnh meme / clip meme trong video (Đạo diễn AI): None = AI quyết định, 0 = không dùng, N = đúng N
    meme_images: int | None = None
    meme_videos: int | None = None
    library: list[LibraryAsset] = field(default_factory=list)  # asset ảnh/video của người dùng
    # Âm thanh ngắn (kind "audio") trong thư viện để Đạo diễn AI gắn vào câu thoại như hiệu ứng (khác nhạc nền `music`)
    sounds: list[LibraryAsset] = field(default_factory=list)
    # Âm thanh ngắn để chọn làm tiếng chuyển cảnh khi style.transition_sound là "auto"
    transition_sounds: list[LibraryAsset] = field(default_factory=list)
    library_mode: str = "off"  # off | auto (LLM tự chọn nếu phù hợp) | selected (asset là nội dung chính)
    work_dir: Path | None = None  # mặc định output/<tiêu-đề>/
    reporter: Reporter = field(default_factory=Reporter)
    # Đạo diễn AI: AI tự lên kịch bản qua nhiều lượt gọi công cụ (tìm asset/meme/clip, thêm/sửa cảnh, tự duyệt)
    director: bool = False
    feedback: str = ""  # góp ý của người dùng để AI sửa lại bản dựng trước (base_script)
    base_script: dict | None = None


@dataclass
class StepImage:
    step: int
    path: Path
    kind: str  # custom | library | web | placeholder
    library_id: str | None = None
    credit: Credit | None = None
    query: str | None = None
    media: str = "image"  # image | video
    position: int = 0  # thứ tự đoạn hình trong bước (một bước có thể ghép nhiều clip)
    # visual: đoạn hình chính của bước | overlay: clip/ảnh lồng trên hình suốt cảnh | sticker: meme bật ra theo câu
    role: str = "visual"
    ref: str | None = None  # vị trí trong kịch bản để web thay đường dẫn bằng id asset: "overlay" | "line:<số thứ tự câu>"
    # Do Đạo diễn AI đặt khi tải về (search_web): tiêu đề riêng của ảnh/clip, hashtag mô tả nội dung hình, có phải meme không
    title: str = ""
    hashtags: list[str] = field(default_factory=list)
    meme: bool = False

    def to_dict(self) -> dict:
        data = asdict(self)
        data["path"] = str(self.path.resolve())
        return data


@dataclass
class RunResult:
    script: Script
    script_file: Path
    work_dir: Path
    video: Path | None = None
    thumbnail: Path | None = None
    duration: float = 0.0
    size: tuple[int, int] = (0, 0)
    images: list[StepImage] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "script": self.script.to_dict(),
            # Ghi công cho nội dung có giấy phép yêu cầu (Creative Commons, kho stock)
            "credits": [img.credit.attribution() for img in self.images if img.credit and img.credit.license],
            "script_file": str(self.script_file.resolve()),
            "work_dir": str(self.work_dir.resolve()),
            "video": {
                "path": str(self.video.resolve()),
                "thumbnail": str(self.thumbnail.resolve()) if self.thumbnail else None,
                "duration": round(self.duration, 2),
                "width": self.size[0],
                "height": self.size[1],
                "title": self.script.title,
                "description": self.script.description or self.script.intro,
                "hashtags": self.script.hashtags,
            }
            if self.video
            else None,
            "images": [img.to_dict() for img in self.images],
        }


def contrast_voice(voice: str, lang_code: str) -> str:
    """Giọng phụ tương phản với giọng chính (nam <-> nữ) cho câu thoại "second" khi người dùng chưa chọn."""
    if provider_of(voice) == "gtts":
        return "gtts:vi" if voice.endswith("-male") else "gtts:vi-male"
    if lang_code == "vi":
        return "vi-VN-HoaiMyNeural" if "NamMinh" in voice else "vi-VN-NamMinhNeural"
    return "en-US-AvaMultilingualNeural" if "Andrew" in voice or "Brian" in voice else "en-US-AndrewMultilingualNeural"


def pick_background(path: Path) -> Path:
    if path.is_dir():
        videos = [p for p in path.iterdir() if p.suffix.lower() in VIDEO_EXTS]
        if not videos:
            raise FileNotFoundError(f"Thư mục {path} không có video nào ({', '.join(sorted(VIDEO_EXTS))}).")
        return random.choice(videos)
    return path


def slugify(text: str) -> str:
    text = text.replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()[:60] or "video"


def _hash(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:10]


CHARS_PER_SECOND = 14.5  # tốc độ đọc trung bình (tiếng Việt, tốc độ gốc), để ước lượng thời lượng lời bình trước khi có giọng
MAX_SEGMENTS = 8         # tối đa số ảnh/clip nối tiếp trong một bước


def speech_seconds(text: str, rate: str | None) -> float:
    """Ước lượng thời lượng đọc một đoạn lời bình theo tốc độ giọng ("+10%")."""
    try:
        speed = 1 + int((rate or "+0%").rstrip("%")) / 100
    except ValueError:
        speed = 1.0
    return len(text) / (CHARS_PER_SECOND * max(speed, 0.3))


def effective_interval(opts: "Options") -> float:
    """Tần suất đổi hình thật sự dùng: không nhanh hơn đoạn hình ngắn nhất mà nhịp dựng cho phép. Người dùng để tự động
    thì theo nhịp dựng (nhịp nhanh đổi hình ~2 giây một lần; 0 = theo số hình có sẵn)."""
    interval = opts.visual_interval if opts.visual_interval > 0 else opts.style.timing.auto_interval
    if interval <= 0:
        return 0.0
    return max(interval, opts.style.timing.min_segment)


def _fill_from_library(script: Script, library: list[LibraryAsset], interval: float, rate: str | None) -> int:
    """Không tìm trên mạng: bước nào thiếu hình (AI không chọn được, hoặc ít hơn số hình tần suất đổi hình đòi hỏi) thì
    lấy thêm asset khớp nhất trong thư viện thay vì để nền chữ, dùng lại asset khi thư viện không đủ.
    Cảnh Đạo diễn AI đã tự xếp hình (visuals) thì giữ nguyên. Trả về số bước được bổ sung."""
    known = {a.id for a in library}
    used: dict[str, int] = {}
    for step in script.steps:
        for ref in (step.library_image, *step.extra_assets, *(v.get("asset") for v in step.visuals)):
            if ref in known:
                used[ref] = used.get(ref, 0) + 1
    changed = 0
    for step in script.steps:
        if step.image or step.visuals:
            continue
        have = [x for x in (step.library_image, *step.extra_assets) if x in known]
        want = min(max(round(speech_seconds(step.narration, rate) / interval), 1), MAX_SEGMENTS) if interval else 1
        if len(have) >= want:
            continue
        text = " ".join([step.heading, step.narration, *step.image_queries])
        more = pick_assets(text, library, used, want - len(have), exclude=have)
        if more:
            ids = have + [a.id for a in more]
            step.library_image, step.extra_assets = ids[0], ids[1:]
            changed += 1
    return changed


ORIENTATIONS = {"16:9": "landscape", "9:16": "portrait", "1:1": "square"}
TITLE_CARD_SECONDS = 2.4  # thời gian tiêu đề lớn hiện ở cảnh Đạo diễn AI chọn (thường là hook)
OVERLAY_POSITION = 100  # thứ tự (trong bước) ghi cho clip lồng / sticker, tách khỏi các đoạn hình chính
STICKER_POSITION = 200

# Chuyển động ảnh theo cảm xúc của câu mở cảnh (khi AI không chọn): kịch tính thì đẩy chậm vào, hào hứng thì lia,
# tỉnh bơ thì đứng yên... Mỗi cảm xúc có vài lựa chọn để các cảnh không cùng một kiểu chuyển động.
MOOD_MOTIONS = {
    "dramatic": ("zoom_in",), "mysterious": ("zoom_in", "pan_up"), "sad": ("zoom_out", "pan_down"),
    "serious": ("zoom_in",), "shocked": ("zoom_in_left", "zoom_in_right"), "hype": ("pan_left", "pan_right"),
    "excited": ("pan_right", "zoom_in_right", "pan_left"), "fast": ("pan_left", "pan_right", "pan_up"),
    "deadpan": ("still",), "sarcastic": ("zoom_in_right", "zoom_in_left", "still"), "warm": ("zoom_out", "pan_right"),
    "curious": ("zoom_in_right", "zoom_in_left"), "thoughtful": ("zoom_out", "pan_up"), "emphatic": ("zoom_in",),
    "neutral": (),
}


def motion_for(step: Step, index: int) -> str | None:
    """Chuyển động ảnh của cảnh: AI chọn thì dùng, không thì theo cảm xúc câu đầu (neutral: luân phiên ngẫu nhiên)."""
    if step.motion:
        return step.motion
    lines = step.acted_lines()
    options = MOOD_MOTIONS.get(lines[0]["mood"], ()) if lines else ()
    return options[index % len(options)] if options else None


def _write_credits(images: list[StepImage], work_dir: Path) -> None:
    credited = [img for img in images if img.credit]
    if not credited:
        return
    lines = ["Nguồn ảnh:"]
    for img in credited:
        lines.append(f"- Bước {img.step}: {img.credit.attribution()}")
    (work_dir / "credits.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _load_credit(path: Path) -> Credit | None:
    try:
        return Credit(**json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def _prepare_images(
    script: Script, work_dir: Path, settings: Settings, size: tuple[int, int], orientation: str, opts: Options,
    fonts: Fonts,
) -> list[list[StepImage]]:
    """Đoạn hình cho từng bước: thường một ảnh/asset, hoặc nhiều clip nối tiếp với bước dùng video."""
    images_dir = work_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    registry = UrlRegistry()
    library = {img.id: img for img in opts.library}
    providers: list[ProviderPool] = []
    video_pools: list[VideoProviderPool] = []
    video_registry = UrlRegistry()
    lock = threading.Lock()
    total, done = len(script.steps), 0
    interval = effective_interval(opts)
    rate = opts.rate or settings.tts_rate

    def segment_count(step: Step, default: int) -> int:
        """Số ảnh/clip nối tiếp cho một bước: theo tần suất đổi hình nếu người dùng đặt, không thì `default`."""
        if not interval:
            return default
        return min(max(round(speech_seconds(step.narration, rate) / interval), 1), MAX_SEGMENTS)

    def provider_pool() -> ProviderPool:
        # Tạo khi cần, để render từ ảnh có sẵn/cache không đòi key
        with lock:
            if not providers:
                providers.append(ProviderPool(settings, opts.search_engine))
                print(f"      Nguồn ảnh: {' → '.join(providers[0].names)}", flush=True)
            return providers[0]

    def video_pool() -> VideoProviderPool:
        with lock:
            if not video_pools:
                video_pools.append(VideoProviderPool(settings))
                names = video_pools[0].names
                print(f"      Nguồn video: {' → '.join(names) if names else '(không có — dùng ảnh)'}", flush=True)
            return video_pools[0]

    def wants_video(step) -> bool:
        return opts.web_media == "video" or (opts.web_media == "auto" and step.media == "video")

    def find_videos(n: int, step) -> list[StepImage]:
        query = step.image_queries[0]
        key = _hash("video", orientation, *step.image_queries)
        count = segment_count(step, max(1, opts.clips_per_step))
        if interval and opts.visual_interval <= 0:
            # Nhịp dồn dập (người dùng không đặt tần suất): tối đa nửa số hình là clip, còn lại ảnh (find_one)
            count = min(max(1, opts.clips_per_step), max(1, count // 2))
        paths = [images_dir / f"step_{n:02d}_{key}_{k}.mp4" for k in range(count)]
        if all(p.exists() for p in paths[:1]):
            cached = [p for p in paths if p.exists()]
            return [StepImage(n, p, "web", credit=_load_credit(p.with_suffix(".json")), query=query, media="video", position=k)
                    for k, p in enumerate(cached)]
        pool = video_pool()
        if not pool.names:
            return []
        found = fetch_videos(step.image_queries, paths, orientation, pool, video_registry)
        if not found:
            print(f"      ⚠️  Không tìm được clip cho bước {n}, chuyển sang tìm ảnh.", flush=True)
            return []
        clips = []
        for k, (path, credit) in enumerate(found):
            path.with_suffix(".json").write_text(json.dumps(asdict(credit), ensure_ascii=False), encoding="utf-8")
            clips.append(StepImage(n, path, "web", credit=credit, query=query, media="video", position=k))
        print(f"      ✓ Bước {n}: {len(clips)} clip — {query} ({', '.join(sorted({c.credit.source for c in clips}))})", flush=True)
        return clips

    def from_visuals(i: int) -> list[StepImage]:
        """Hình do Đạo diễn AI chọn sẵn: asset thư viện hoặc ảnh/clip đã tải về, theo đúng thứ tự."""
        out = []
        for ref in script.steps[i].visuals:
            if ref.get("asset"):
                lib = library.get(ref["asset"])
                if lib and Path(lib.path).exists():
                    out.append(StepImage(i + 1, Path(lib.path), "library", library_id=lib.id, media=lib.kind, position=len(out)))
            elif ref.get("path") and Path(ref["path"]).exists():
                credit = ref.get("credit")
                # kind/library_id: hình ghim lại từ video cũ (project.revoice_spec) giữ nguyên loại, nên cách hiển thị
                # (_style_for: asset thư viện/ảnh tự chọn hiện trọn khung) và ghi công không đổi
                out.append(StepImage(
                    i + 1, Path(ref["path"]), ref.get("kind") or "web", library_id=ref.get("library_id"),
                    credit=Credit(**credit) if isinstance(credit, dict) else None,
                    query=ref.get("query"), media=ref.get("media") or "image", position=len(out),
                    title=ref.get("title") or "", hashtags=list(ref.get("hashtags") or []), meme=bool(ref.get("meme")),
                ))
        return out

    def find_images(n: int, step: Step, count: int) -> list[StepImage]:
        """Nhiều ảnh nối tiếp cho một bước (tần suất đổi hình cao): mỗi ảnh thử các query theo thứ tự xoay vòng."""
        key = _hash(orientation, *step.image_queries)
        queries = step.image_queries
        out: list[StepImage] = []
        for k in range(count):
            path = images_dir / f"step_{n:02d}_{key}{'' if k == 0 else f'_{k}'}.jpg"
            credit_path = path.with_suffix(".json")
            order = queries[k % len(queries):] + queries[:k % len(queries)]
            if path.exists():
                out.append(StepImage(n, path, "web", credit=_load_credit(credit_path), query=order[0], position=len(out)))
                continue
            credit = fetch_image(order, path, orientation, provider_pool(), registry)
            if credit:
                credit_path.write_text(json.dumps(asdict(credit), ensure_ascii=False), encoding="utf-8")
                out.append(StepImage(n, path, "web", credit=credit, query=order[0], position=len(out)))
        if out:
            print(f"      ✓ Bước {n}: {len(out)}/{count} ảnh — {queries[0]}", flush=True)
        return out

    def find(i: int) -> list[StepImage]:
        step = script.steps[i]
        n = i + 1
        if step.visuals:
            chosen = from_visuals(i)
            if chosen:
                return chosen
            print(f"      ⚠️  Hình AI chọn cho bước {n} không còn, chuyển sang nguồn khác.", flush=True)
        lib = library.get(step.library_image or "")
        if lib and step.extra_assets and Path(lib.path).exists():
            # Render lại: bước đã có nhiều asset nối tiếp
            ids = [lib.id] + [x for x in step.extra_assets if x in library and Path(library[x].path).exists()]
            return [StepImage(n, Path(library[x].path), "library", library_id=x, media=library[x].kind, position=k)
                    for k, x in enumerate(ids)]
        found = find_one(i)
        return found if isinstance(found, list) else [found]

    def find_one(i: int) -> StepImage | list[StepImage]:
        step = script.steps[i]
        n = i + 1
        if step.image:
            custom = Path(step.image).expanduser()
            if not custom.is_absolute():
                custom = work_dir / custom
            if custom.exists():
                media = "video" if custom.suffix.lower() in VIDEO_EXTS else "image"
                return StepImage(n, custom, "custom", media=media)
            print(f"      ⚠️  Không thấy ảnh tự chọn {custom}, chuyển sang nguồn khác.", flush=True)

        lib = library.get(step.library_image or "")
        if lib:
            if Path(lib.path).exists():
                label = "video" if lib.kind == "video" else "ảnh"
                print(f"      ✓ Bước {n}: {label} thư viện ({lib.id})", flush=True)
                return StepImage(n, Path(lib.path), "library", library_id=lib.id, media=lib.kind)
            print(f"      ⚠️  Asset thư viện {lib.id} không còn trên đĩa, chuyển sang tìm kiếm.", flush=True)

        query = step.image_queries[0] if step.image_queries else None
        tried_video = False
        if opts.web_images and step.image_queries and wants_video(step):
            tried_video = True
            clips = find_videos(n, step)
            if clips:
                more = segment_count(step, len(clips)) - len(clips)
                images = find_images(n, step, more) if more > 0 and opts.visual_interval <= 0 else []
                if not images:
                    return clips
                # Nhịp dồn dập: ảnh xen giữa các clip để đủ số hình
                mixed = [img for pair in zip_longest(clips, images) for img in pair if img]
                for k, img in enumerate(mixed):
                    img.position = k
                return mixed
        if opts.web_images and step.image_queries:
            wanted = segment_count(step, 1)
            if wanted > 1:
                images = find_images(n, step, wanted)
                if images:
                    return images
            else:
                path = images_dir / f"step_{n:02d}_{_hash(orientation, *step.image_queries)}.jpg"
                credit_path = path.with_suffix(".json")
                if path.exists():
                    return StepImage(n, path, "web", credit=_load_credit(credit_path), query=query)
                credit = fetch_image(step.image_queries, path, orientation, provider_pool(), registry)
                if credit:
                    credit_path.write_text(json.dumps(asdict(credit), ensure_ascii=False), encoding="utf-8")
                    print(f"      ✓ Ảnh bước {n}: {query} ({credit.source})", flush=True)
                    return StepImage(n, path, "web", credit=credit, query=query)
            if not tried_video:
                clips = find_videos(n, step)
                if clips:
                    print(f"      ✓ Bước {n}: không có ảnh phù hợp, dùng clip video thay thế.", flush=True)
                    return clips
            print(f"      ⚠️  Không tìm được ảnh cho bước {n}, dùng ảnh nền thay thế.", flush=True)
        # Lưu tên khác để lần chạy sau vẫn thử tìm ảnh thật
        placeholder = images_dir / f"step_{n:02d}_{_hash(step.heading, step.narration)}_placeholder.jpg"
        make_placeholder("" if opts.style.no_text else step.heading or step.narration[:60], placeholder, size, fonts)
        return StepImage(n, placeholder, "placeholder", query=query)

    def job(i: int) -> list[StepImage]:
        nonlocal done
        result = find(i)
        with lock:
            done += 1
            opts.reporter.stage("images", f"Đã có ảnh {done}/{total}", done / total)
        return result

    with ThreadPoolExecutor(max_workers=4) as pool:
        steps = list(pool.map(job, range(total)))
    _write_credits([img for seg in steps for img in seg], work_dir)
    return steps


def resolve_media(ref: dict | None, library: dict[str, LibraryAsset], step: int, role: str, position: int,
                  key: str) -> StepImage | None:
    """Ảnh/clip mà kịch bản trỏ tới (asset thư viện hoặc file AI đã tải về), nếu file còn trên đĩa."""
    if not isinstance(ref, dict):
        return None
    if ref.get("asset"):
        lib = library.get(ref["asset"])
        if lib and Path(lib.path).exists():
            return StepImage(step, Path(lib.path), "library", library_id=lib.id, media=lib.kind, position=position,
                             role=role, ref=key)
        return None
    path = Path(ref["path"]) if ref.get("path") else None
    if not path or not path.exists():
        return None
    credit = ref.get("credit")
    media = "video" if ref.get("media") == "video" or path.suffix.lower() in VIDEO_EXTS else "image"
    return StepImage(step, path, "web", credit=Credit(**credit) if isinstance(credit, dict) else None,
                     query=ref.get("query"), media=media, position=position, role=role, ref=key,
                     title=ref.get("title") or "", hashtags=list(ref.get("hashtags") or []), meme=bool(ref.get("meme")))


def _prepare_extras(script: Script, library: dict[str, LibraryAsset]) -> tuple[list[StepImage | None], list[dict[int, StepImage]]]:
    """Clip/ảnh lồng suốt cảnh và sticker meme (ảnh hoặc clip) theo câu thoại của từng bước."""
    overlays: list[StepImage | None] = []
    stickers: list[dict[int, StepImage]] = []
    for i, step in enumerate(script.steps):
        overlay = step.overlay or {}
        overlays.append(resolve_media(overlay.get("ref"), library, i + 1, "overlay", OVERLAY_POSITION, "overlay"))
        by_line = {}
        for j, line in enumerate(step.acted_lines()):
            img = resolve_media(line.get("sticker"), library, i + 1, "sticker", STICKER_POSITION + j, f"line:{j}")
            if img:
                by_line[j] = img
        stickers.append(by_line)
    return overlays, stickers


# Video câm (toán học / khoa học, chỉ hình và công thức): không lời, mỗi từ của lời bình đọc thành "..." bằng ZeroTTS (giọng duy nhất ngân được dấu câu thay vì im lặng)
MUTE_VOICE = "zerotts:maichi"


def mute_text(text: str) -> str:
    """Lời bình của video câm: mỗi từ thành "...", giữ nhịp dài ngắn của câu gốc."""
    return re.sub(r"\S+", "...", text)


def apply_mute(opts: Options) -> None:
    """Video câm (video_type "mute") là video toán học / khoa học chỉ có hình và công thức: không chữ giải thích nào trên hình
    (không phụ đề, tiêu đề, nhãn, chữ meme). Công thức, đồ thị, hình do Đạo diễn AI lập trình bằng code ManimGL nên bắt buộc dùng
    cả hai (Kịch bản nhanh và renderer cổ điển chỉ ghép ảnh/clip); giọng văn nghiêm túc, không hài/meme. Gọi nhiều lần cũng được."""
    if opts.video_type != "mute":
        return
    opts.style.subtitle_style, opts.style.no_text = "none", True
    opts.director, opts.renderer, opts.writing_style = True, "manim", "narrator"
    opts.voice_mute = True


def _prepare_audio(
    script: Script, work_dir: Path, voices: list[tuple[str, str, str]], reporter: Reporter,
    fallback_lang: str, effect: str = "none", by_scene: bool = False, steady: bool = False, mute: bool = False,
) -> dict[str, Path]:
    """Giọng đọc cho mở đầu, từng bước và lời kết.

    voices: (giọng, tốc độ, cao độ) của từng người nói, người đầu là giọng chính.
    by_scene: mỗi bước một người đọc, xoay vòng theo thứ tự (mở đầu/lời kết là giọng chính); không thì câu thoại đọc bằng
    giọng của nhân vật được gán ("voice": "second"...). Phần có câu thoại diễn xuất (lines): mỗi câu đọc riêng với cảm xúc
    (tốc độ/cao độ lệch quanh mức của người nói, trừ khi steady) và giọng của nó, rồi ghép thành một file cho phần đó.
    mute: video câm, đọc mute_text() thay cho lời bình.
    """
    audio_dir = work_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    parts = [(script.intro, acted(script.intro_lines, script.intro)), (script.outro, acted(script.outro_lines, script.outro))]
    parts += [(s.narration, s.acted_lines()) for s in script.steps]

    def job_for(key: str, text: str, voice: str, r: str, p: str) -> TtsJob:
        if mute:
            text = mute_text(text)
        # Giữ khóa cache cũ khi không đổi cao độ (render lại không phải tạo lại giọng)
        parts = (text, voice, r) if p == "+0Hz" else (text, voice, r, p)
        if effect != "none":
            parts += (effect,)
        return TtsJob(text, audio_dir / f"{key}_{_hash(*parts)}.mp3", voice, rate=r, pitch=p)

    texts: dict[str, tuple[str, tuple[str, str, str]]] = {}
    performed: dict[str, list[tuple[TtsJob, dict]]] = {}
    keys = ["intro", "outro", *(f"step_{i + 1:02d}" for i in range(len(script.steps)))]
    for k, (key, (text, lines)) in enumerate(zip(keys, parts)):
        own = (k - 2) % len(voices) if by_scene and k >= 2 else 0
        if lines:
            performed[key] = []
            for j, line in enumerate(lines):
                voice, base_rate, base_pitch = voices[own if by_scene else speaker_of(line, len(voices))]
                r, p = (base_rate, base_pitch) if steady else prosody(base_rate, base_pitch, line["mood"])
                performed[key].append((job_for(f"{key}_l{j + 1:02d}", line["text"], voice, r, p), line))
        else:
            texts[key] = (text, voices[own])
    jobs: dict[str, TtsJob] = {key: job_for(key, text, *speaker) for key, (text, speaker) in texts.items() if text}
    all_jobs = list(jobs.values()) + [job for lines in performed.values() for job, _ in lines]
    synthesize_many(
        all_jobs,
        voices[0][1],
        voices[0][2],
        on_progress=lambda d, t: reporter.stage("audio", f"Giọng đọc {d}/{t}", d / t),
        fallback_lang=fallback_lang,
        effect=effect,
    )
    paths = {key: job.path for key, job in jobs.items()}
    for key, lines in performed.items():
        out = audio_dir / f"{key}_{_hash(*(str(job.path.name) for job, _ in lines))}.acted.wav"
        if not out.exists():
            assemble([(job.path, line["text"], line["mood"]) for job, line in lines], out)
        paths[key] = out
    return paths


def _cast_voices(cast: VoiceCast, voice: str, rate: str, pitch: str, tuning: dict | None) -> list[tuple[str, str, str]]:
    """(giọng, tốc độ, cao độ) của từng người nói trong dàn giọng. Giọng thêm có tốc độ/cao độ riêng thì cộng cùng phần AI
    tinh chỉnh như giọng chính; không đặt thì theo mức chung (đã tinh chỉnh)."""
    voices = [(voice, rate, pitch)]
    for extra in cast.extra:
        r, p = apply_tuning(extra.rate or "+0%", extra.pitch or "+0Hz", tuning)
        voices.append((extra.voice, r if extra.rate else rate, p if extra.pitch else pitch))
    return voices


def _transition_sounds(scene_steps: list[Step | None], opts: Options) -> list[str | Path | None]:
    """Tiếng phát khi chuyển vào từng cảnh (cảnh đầu không có), khi người dùng chọn tiếng chuyển cảnh khác mặc định.

    auto: tiếng Đạo diễn AI đặt cho cảnh (transition_sound); cảnh không có thì lần lượt dùng các âm thanh trong thư viện trông
    như tiếng chuyển cảnh (whoosh, swoosh, "chuyển cảnh"...), thư viện không có thì tiếng "vút" tổng hợp."""
    mode = opts.style.transition_sound
    if mode in ("default", "off"):
        return [None] * len(scene_steps)
    if mode == "asset":
        fixed: str | Path | None = opts.style.transition_sound_file
    elif mode != "auto":
        fixed = mode
    else:
        files = {a.id: Path(a.path) for a in [*opts.transition_sounds, *opts.sounds] if Path(a.path).exists()}
        pool = [files[a.id] for a in opts.transition_sounds if a.id in files and is_transition_sound(a.search_text())]
        out: list[str | Path | None] = [None]
        for i, step in enumerate(scene_steps[1:]):
            chosen = resolve_transition(step.transition_sound if step else None, files)
            out.append(chosen or (pool[i % len(pool)] if pool else "whoosh"))
        return out
    return [None, *([fixed] * (len(scene_steps) - 1))]


def manim_module():
    """Gói videogen_manim (renderer ManimGL). Nằm ở engine-manim/ cạnh engine/ (đổi bằng MANIM_ENGINE_DIR) và chỉ chứa
    phần dựng hình: nó dùng các scene, timeline và track âm thanh của engine này."""
    manim_dir = str(Path(os.getenv("MANIM_ENGINE_DIR") or ENGINE_DIR.parent / "engine-manim").resolve())
    if manim_dir not in sys.path:
        sys.path.insert(0, manim_dir)
    try:
        import videogen_manim
    except ImportError as e:
        raise ConfigError(f"Renderer ManimGL chưa sẵn sàng ({e}): pip install -r engine-manim/requirements.txt") from e
    return videogen_manim


def renderer_for(name: str):
    """Hàm dựng video (cùng chữ ký với video_builder.build_video) của renderer `name`."""
    return manim_module().build_video if name == "manim" else build_video


def _style_for(image: StepImage, opts: Options) -> str:
    if opts.image_style in ("cover", "frame"):
        return opts.image_style
    return "frame" if image.kind in ("custom", "library") else "cover"


def run(
    topic: str | None,
    out_path: str | None,
    script_path: str | None,
    opts: Options,
    script_data: dict | None = None,
) -> RunResult:
    """Chạy toàn bộ pipeline. Kịch bản lấy từ (theo thứ tự ưu tiên): script_data, script_path, hoặc LLM."""
    settings = load_settings()
    reporter = opts.reporter
    # Video câm: đặt trước Đạo diễn AI (nó chừa chỗ cho phụ đề, kiểm tra code ManimGL)
    apply_mute(opts)
    voice = opts.voice or settings.tts_voice
    voice2 = opts.voice2 if opts.voice2 and opts.voice2 != voice else None
    rate = opts.rate or settings.tts_rate
    pitch = opts.pitch or "+0Hz"
    lang = language_for(opts.language)
    style = opts.style
    fonts = resolve_fonts(settings.font_path, lang.code)
    bg_video = pick_background(opts.bg_video) if opts.bg_video else None
    if bg_video:
        # Nửa trên gần vuông -> tìm ảnh vuông cho vừa khung
        size, orientation, layout = split_sizes(opts.resolution)[0], "square", "9:16 chia đôi"
        frame_size = aspect_size("9:16", opts.resolution)
    else:
        size, orientation, layout = aspect_size(opts.aspect, opts.resolution), ORIENTATIONS[opts.aspect], opts.aspect
        frame_size = size

    director_dir = None
    if opts.director and script_data is None and not script_path:
        from .director import direct

        # Thư mục làm việc có trước kịch bản: AI tải ảnh/clip vào đó trong lúc lên kịch bản
        director_dir = opts.work_dir or OUTPUT_ROOT / slugify(short_title(topic or "video"))
        director_dir.mkdir(parents=True, exist_ok=True)
        print(f"[1/4] Đạo diễn AI đang lên kịch bản cho: {short_title(topic, 80)!r} ...", flush=True)
        script_data = direct(topic, settings, opts, director_dir, orientation).to_dict()
    reporter.stage("script", "Đang chuẩn bị kịch bản")
    if script_path and script_data is None:
        # Kịch bản người dùng tự sửa: đọc tại chỗ, không ghi đè
        script_file = Path(script_path)
        script = Script.load(script_file)
        work_dir = opts.work_dir or script_file.parent
        work_dir.mkdir(parents=True, exist_ok=True)
        print(f"[1/4] Dùng kịch bản có sẵn: {script_file}", flush=True)
    else:
        if script_data is not None:
            script = parse_script(script_data, default_title=short_title(topic or "video"))
            print("[1/4] Dùng kịch bản được cung cấp", flush=True)
        else:
            print(f"[1/4] DeepSeek đang viết kịch bản cho: {short_title(topic, 80)!r} ({len(topic)} ký tự) ...", flush=True)
            reporter.stage("script", "DeepSeek đang viết kịch bản")
            library = opts.library if opts.library_mode != "off" else []
            voice_desc = None
            if opts.ai_voice:
                voice_desc = f"{voice}, cao độ {pitch}, tốc độ {rate}"
                if opts.voice_effect != "none":
                    voice_desc += f", hiệu ứng {opts.voice_effect}"
            cast = opts.voice_cast
            if cast:
                cast_voices = [voice, *(v.voice for v in cast.extra)]
                cast_text, speakers, rule = cast_note(cast_voices, cast.names), cast.speakers if cast.by_character else (), \
                    voice_rule(cast, cast_voices)
            else:
                cast_text, speakers, rule = cast_note([voice, voice2 or contrast_voice(voice, lang.code)]), None, ""
            script = generate_script(
                topic, settings, opts.num_steps, opts.language, library, opts.library_mode, opts.web_media,
                video_type=opts.video_type, tone=opts.tone, length=opts.length, voice=voice_desc,
                writing=opts.writing_style, cast=cast_text, speakers=speakers, cast_rule=rule,
            )
        work_dir = opts.work_dir or director_dir or OUTPUT_ROOT / slugify(script.title)
        work_dir.mkdir(parents=True, exist_ok=True)
        script_file = work_dir / "script.json"
        script.save(script_file)
    if script.voice_tuning:
        # Giọng chung của video = giọng người dùng chọn + phần AI tinh chỉnh (ghi lại để web hiện và nghe thử đúng mức)
        base_rate, base_pitch = rate, pitch
        rate, pitch = apply_tuning(base_rate, base_pitch, script.voice_tuning)
        script.voice_tuning.update(base_rate=base_rate, base_pitch=base_pitch, final_rate=rate, final_pitch=pitch)
        reason = f" — {script.voice_tuning['reason']}" if script.voice_tuning.get("reason") else ""
        print(f"      AI tinh chỉnh giọng: cao độ {base_pitch} → {pitch}, tốc độ {base_rate} → {rate}{reason}", flush=True)
        if script_data is not None or not script_path:
            script.save(script_file)
    if not opts.web_images and opts.library:
        pool = opts.library
        if script.format == "director":
            # Meme là điểm nhấn Đạo diễn AI tự đặt (và đếm theo số lượng người dùng yêu cầu), không dùng làm hình lấp chỗ trống
            from .director import _is_meme
            pool = [a for a in pool if not _is_meme(a)] or pool
        filled = _fill_from_library(script, pool, effective_interval(opts), opts.rate or settings.tts_rate)
        if filled:
            print(f"      Không tìm trên mạng: bổ sung hình từ thư viện cho {filled} bước chưa có hình", flush=True)
            if script_data is not None or not script_path:  # kịch bản người dùng tự sửa thì không ghi đè
                script.save(script_file)
    print(f"      Tiêu đề: {script.title} — {len(script.steps)} bước", flush=True)
    print(f"      Kịch bản: {script_file}", flush=True)
    reporter.stage("script", f"Kịch bản: {script.title}", 1.0)

    result = RunResult(script=script, script_file=script_file, work_dir=work_dir)
    if opts.script_only:
        print("✅ Đã lưu kịch bản. Sửa file rồi chạy lại với --script để render video.", flush=True)
        return result

    print("[2/4] Lấy ảnh/clip minh họa (song song) ...", flush=True)
    reporter.stage("images", "Đang lấy ảnh/clip minh họa")
    steps = _prepare_images(script, work_dir, settings, size, orientation, opts, fonts)
    library = {a.id: a for a in opts.library}
    # Âm thanh thư viện mà kịch bản gắn vào câu thoại: id -> file (thiếu file thì bỏ qua, không làm hỏng cả video)
    sound_files = {a.id: Path(a.path) for a in opts.sounds if Path(a.path).exists()}
    used_sounds = [l["sound"] for st in script.steps for l in st.acted_lines() if l.get("sound") in sound_files]
    if used_sounds:
        print(f"      Âm thanh từ thư viện: {len(used_sounds)} lần ({len(set(used_sounds))} tiếng khác nhau)", flush=True)
    step_overlays, step_stickers = _prepare_extras(script, library)
    result.images = [img for seg in steps for img in seg]
    result.images += [img for img in step_overlays if img] + [img for by_line in step_stickers for img in by_line.values()]

    director = script.format == "director"
    cast = opts.voice_cast
    if cast:
        voices = _cast_voices(cast, voice, rate, pitch, script.voice_tuning)
        by_scene = cast.count > 1 and cast.switch == "scene"
        voice_label = f"{voice}" if cast.count == 1 else \
            f"{cast.count} giọng {'đổi theo cảnh' if by_scene else 'theo nhân vật'}: " + ", ".join(
                f"{v} {r} {p}" + (f" ({name})" if name else "") for (v, r, p), name in zip(voices, cast.names))
    else:
        all_lines = [*acted(script.intro_lines, script.intro), *acted(script.outro_lines, script.outro),
                     *(l for st in script.steps for l in st.acted_lines())]
        dialogue = any(l.get("voice") == "second" for l in all_lines)
        if dialogue and not voice2:
            voice2 = contrast_voice(voice, lang.code)
        voices = [(voice, rate, pitch)] + ([(voice2, rate, pitch)] if voice2 else [])
        # Cách cũ: giọng thứ hai đọc xen kẽ các bước, trừ khi kịch bản là hội thoại (câu "second" = nhân vật 2)
        by_scene = bool(voice2) and not director and not dialogue
        voice_label = (f"{voice}, giọng phụ {voice2}" if director or dialogue else f"{voice} + {voice2} xen kẽ") if voice2 else voice
    mute = opts.voice_mute
    if mute:
        # Video câm: một giọng ZeroTTS (giọng khác không ngân được "...", chỉ ra khoảng lặng)
        voice = voice if provider_of(voice) == "zerotts" else MUTE_VOICE
        voices, by_scene, voice_label = [(voice, rate, pitch)], False, f"{voice}, video câm"
    effect_label = f", hiệu ứng {opts.voice_effect}" if opts.voice_effect != "none" else ""
    steady_label = ", giữ giọng đều" if opts.voice_steady else ""
    print(f"[3/4] Tạo giọng đọc ({voice_label}, tốc độ {rate}, cao độ {pitch}{effect_label}{steady_label}) ...", flush=True)
    reporter.stage("audio", "Đang tạo giọng đọc")
    audio = _prepare_audio(
        script, work_dir, voices, reporter, lang.code, opts.voice_effect, by_scene=by_scene, steady=opts.voice_steady,
        mute=mute,
    )

    def segments(images: list[StepImage]) -> list[Segment]:
        return [Segment(img.path, img.media, _style_for(img, opts)) for img in images]

    # Có clip video: mở đầu/kết thúc là montage cắt nhanh từ clip của các bước thay vì một ảnh tĩnh
    has_clips = any(img.media == "video" for seg in steps for img in seg)
    intro_imgs = [seg[0] for seg in steps[:4]] if has_clips else steps[0][:1]
    outro_imgs = [seg[-1] for seg in steps[-3:]] if has_clips else steps[-1][-1:]
    if all(img.kind == "placeholder" for img in intro_imgs):
        # Ảnh nền chữ của bước 1 sẽ chồng lên tiêu đề: mở đầu bằng nền gradient trơn
        blank = work_dir / "images" / "intro_placeholder.jpg"
        make_placeholder("", blank, size, fonts)
        intro_imgs = [StepImage(0, blank, "placeholder")]

    def badge(label: str, heading: str) -> Layer | None:
        # Nhãn trượt vào từ trái (kèm tiếng "tách" nếu bật hiệu ứng âm thanh)
        reserve = round(min(size) * 0.2) if style.logo else 0  # logo nằm ở góc trên phải
        canvas = render_step_badge(label, heading, size, fonts, style.accent, reserve_right=reserve)
        return Layer.from_canvas(canvas, start=0.2, enter="slide_left", enter_dur=0.45)

    head = style.timing.head

    def acting(step: Step, index: int, path: Path | None, not_before: float = 0.0,
               taken: str | None = None) -> tuple[list[Layer | None], list[ClipOverlay], list, list]:
        """Hiệu ứng theo từng câu thoại: sticker meme (ảnh, hoặc clip video bật ra), chữ nhấn mạnh, zoom giật/rung,
        âm thanh meme.

        not_before: lớp hình (sticker, chữ nhấn mạnh) chờ tới thời điểm này (vd sau khi tiêu đề lớn biến mất).
        taken: góc khung đã có clip lồng suốt cảnh, sticker tránh góc đó.
        """
        lines = step.acted_lines()
        times = load_line_times(path) if path and lines else None
        if not times or len(times) != len(lines):
            return [], [], [], []
        overlays, clips, camera, sounds = [], [], [], []
        slots = iter([s for s in STICKER_SLOTS[:4] if s != taken] * 8)
        stickers = step_stickers[index] if index < len(step_stickers) else {}
        for j, (line, span) in enumerate(zip(lines, times)):
            start, end = span["start"], span["end"]
            if line.get("camera"):
                camera.append((start, line["camera"]))
            if line.get("sound") in sound_files:  # tiếng thật trong thư viện thay cho sfx tổng hợp
                sounds.append((max(0.0, start - 0.05), sound_files[line["sound"]]))
            elif line.get("sfx"):
                sounds.append((max(0.0, start - 0.05), line["sfx"]))
            show = max(head + start, not_before)
            sticker = stickers.get(j)
            if sticker and head + end + 0.5 - show > 0.8:
                if sticker.media == "video":
                    # Clip meme/reaction chen vào đúng câu thoại, giữ thêm một chút cho "miếng" hài ngấm
                    clips.append(ClipOverlay(sticker.path, next(slots), show, head + max(end + 0.6, start + 2.0)))
                else:
                    overlays.append(sticker_layer(sticker.path, size, next(slots), show, head + end + 0.5))
            pop_end = head + max(end, start + 1.2)
            if line.get("pop_text") and not style.no_text:  # luôn hiện đủ 1,2 giây, kể cả khi phải chờ tiêu đề
                overlays.append(pop_text_layer(line["pop_text"], size, fonts, style.accent, show, max(pop_end, show + 1.2)))
        return overlays, clips, camera, sounds

    def beats(step: Step, path: Path | None) -> list[tuple[float, float, str]]:
        """Câu thoại của cảnh (bắt đầu, kết thúc, lời) tính bằng giây trong cảnh: để code ManimGL đồng bộ với lời đọc."""
        lines = step.acted_lines()
        times = load_line_times(path) if path and lines else None
        if not times or len(times) != len(lines):
            return []
        return [(head + span["start"], head + span["end"], line["text"]) for line, span in zip(lines, times)]

    def scene(images: list[StepImage], key: str, narration: str, overlays: list[Layer | None], pop: bool,
              step: Step | None = None, not_before: float = 0.0, index: int = -1) -> Scene:
        path = audio.get(key)
        layers = [o for o in overlays if o]
        clips: list[ClipOverlay] = []
        taken = None
        lay = step_overlays[index] if step and 0 <= index < len(step_overlays) else None
        if lay and step and step.overlay:
            taken = step.overlay["position"]
            if lay.media == "video":
                # Clip lồng trên ảnh nền suốt cảnh: hình không chỉ là ảnh tĩnh mà có video chạy bên trong
                clips.append(ClipOverlay(lay.path, taken, max(0.25, not_before), None, big=True))
            else:
                layers.append(sticker_layer(lay.path, size, taken, max(0.25, not_before), None))
        extra, line_clips, camera, sounds = acting(step, index, path, not_before, taken) if step else ([], [], [], [])
        code = step.manim_code if step and opts.renderer == "manim" else None
        return Scene(
            segments=segments(images), audio_path=path, narration=narration, overlays=layers + [o for o in extra if o],
            words=load_words(path) if path else None, pops=[0.2] if pop and layers else [], camera=camera, sounds=sounds,
            clips=clips + line_clips, motion=motion_for(step, index) if step else None,
            code=code, beats=beats(step, path) if code else [],
        )

    text = not style.no_text  # video câm: không tiêu đề, nhãn, chữ meme, lời kêu gọi
    if director:
        # Mỗi bước là một cảnh tự do: tiêu đề lớn chỉ hiện vài giây ở cảnh AI chọn, nhãn chỉ khi AI đặt tên cảnh
        scenes = []
        for i, step in enumerate(script.steps):
            overlays: list[Layer | None] = []
            # Tiêu đề lớn chiếm giữa khung vài giây đầu: chữ meme, sticker, chữ nhấn mạnh hiện sau đó để không chồng nhau
            clear_at = TITLE_CARD_SECONDS if step.title_card and text else 0.0
            if step.title_card and text:
                for layer in title_layers(script.title, "", size, fonts, style.accent):
                    layer.end = TITLE_CARD_SECONDS
                    overlays.append(layer)
            elif step.heading and text:
                overlays.append(badge("", step.heading))
            if step.meme and text:
                overlays += meme_caption_layers(step.meme.get("top", ""), step.meme.get("bottom", ""), size, fonts,
                                                max(0.1, clear_at))
            if i == len(script.steps) - 1 and style.cta and text:
                overlays.append(cta_layer(style.cta, size, fonts, style.accent, start=1.0))
            scenes.append(scene(steps[i], f"step_{i + 1:02d}", step.narration, overlays, bool(step.heading), step, clear_at, i))
    else:
        subtitle = tagline(lang, opts.video_type, len(script.steps))
        title = title_layers(script.title, subtitle, size, fonts, style.accent) if text else []
        scenes = [scene(intro_imgs, "intro", script.intro, title, False)]
        for i, step in enumerate(script.steps):
            label = step_label(lang, opts.video_type, i + 1)
            scenes.append(scene(steps[i], f"step_{i + 1:02d}", step.narration, [badge(label, step.heading)] if text else [], True,
                                step, index=i))
        if script.outro or style.cta:
            outro = [badge(lang.done, "")] if text else []
            if style.cta and text:
                outro.append(cta_layer(style.cta, size, fonts, style.accent))
            scenes.append(scene(outro_imgs, "outro", script.outro, outro, True))
    scene_steps: list[Step | None] = list(script.steps) if director else \
        [None, *script.steps, *([None] if len(scenes) > len(script.steps) + 1 else [])]
    entering = _transition_sounds(scene_steps, opts)
    for sc, sound in zip(scenes, entering):
        sc.enter_sound = sound
    if any(entering):
        names = [s.name if isinstance(s, Path) else s for s in entering if s]
        print(f"      Tiếng chuyển cảnh: {', '.join(dict.fromkeys(names))} ({len(names)} lần)", flush=True)
    clip_count = sum(1 for seg in steps for img in seg if img.media == "video")
    if clip_count:
        print(f"      Ghép {clip_count} clip video từ {sum(1 for s in steps if any(i.media == 'video' for i in s))} bước", flush=True)

    render = renderer_for(opts.renderer)
    engine_label = " bằng ManimGL" if opts.renderer == "manim" else ""
    print(f"[4/4] Dựng video {layout} ({len(scenes)} cảnh){engine_label} ...", flush=True)
    reporter.stage("render", f"Đang dựng video {layout}{engine_label}")
    if bg_video:
        print(f"      Video nền: {bg_video}", flush=True)
    final_out = Path(out_path) if out_path else work_dir / f"{slugify(script.title)}.mp4"
    final_out.parent.mkdir(parents=True, exist_ok=True)
    thumbnail = final_out.with_suffix(".jpg")
    result.duration = render(
        scenes,
        final_out,
        aspect=opts.aspect,
        resolution=opts.resolution,
        music_path=opts.music,
        music_volume=opts.music_volume,
        fonts=fonts,
        work_dir=work_dir,
        bg_video=bg_video,
        logger=reporter.render_logger(),
        thumbnail_path=thumbnail,
        style=style,
    )
    result.video, result.thumbnail, result.size = final_out, thumbnail, frame_size
    reporter.stage("render", "Hoàn tất", 1.0)
    print(f"✅ Hoàn tất! Video: {final_out.resolve()}", flush=True)
    return result
