"""Dự án video (project): mô tả mọi thứ đã làm ra một video, để engine mở lại video cũ mà không phải tạo lại.

Một job xong để lại trong thư mục làm việc của nó: spec.json (tùy chọn), script.json, result.json (hình/clip từng bước), audio/
(giọng từng cảnh + thời điểm từng từ/câu), manim_code/ (clip cảnh vẽ bằng code). Project gom chúng thành một bản mô tả:

    tùy chọn  ->  kịch bản  ->  từng CẢNH: lời, giọng (file + thời điểm từng câu/từ), hình/clip, clip code, thời điểm bắt đầu /
    thời lượng / kiểu chuyển cảnh trong video  ->  nhạc, file video ra

Tính năng sau này (thay giọng/nhạc, sửa lời một cảnh rồi dựng lại, ghép cảnh của video cũ vào video mới...) đọc/sửa project
này thay vì đoán lại từ đống file. Hai nguồn:
- project.json: bản chụp ghi ngay khi job xong (job.py gọi snapshot) hoặc do `python -m videogen project <thư mục> --save`.
  Đường dẫn trong file tính từ thư mục job (chép/đổi chỗ thư mục job vẫn mở được). Có vân tay của script.json + spec.json: sửa
  tay các file đó thì bản chụp cũ không còn đúng, load_project tự dựng lại từ file.
- reconstruct(): dựng lại từ chính các file trên, dùng cho video làm trước khi có project.json. Thời điểm từng cảnh tính bằng
  đúng hàm của renderer (video_builder.plan_timeline) nên tổng thời lượng phải khớp video đã xuất: lệch là dấu hiệu file giọng
  hay kịch bản không còn như lúc dựng (ghi vào Project.problems).

Chỉ đọc: không gọi AI, không tạo giọng, không tải ảnh.
"""
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

SCHEMA = 1
FILE = "project.json"
DURATION_TOLERANCE = 0.12  # giây: tổng thời lượng dựng lại so với video đã xuất

# Tên file do pipeline đặt: <khóa>_<băm 10 ký tự>.mp3 | .acted.wav (câu diễn xuất ghép lại), <khóa>_l<số câu>_<băm>.mp3 (từng
# câu), scene_<số cảnh>_<băm 12>.mp4 (clip cảnh code)
_AUDIO = re.compile(r"^(?P<key>intro|outro|step_\d+)_[0-9a-f]{10}\.(?:acted\.wav|mp3)$")
_LINE = re.compile(r"^(?P<key>intro|outro|step_\d+)_l(?P<n>\d+)_[0-9a-f]{10}\.mp3$")
_CLIP = re.compile(r"^scene_(?P<n>\d+)_[0-9a-f]{12}\.mp4$")
# Khóa chứa đường dẫn file trong project.json (lưu tương đối so với thư mục job nếu nằm trong đó)
_PATH_KEYS = {"file", "words", "clip", "thumbnail"}


class ProjectError(Exception):
    """Thư mục không đủ file để mở thành project."""


# ===== Mô hình =====


@dataclass
class VisualRecord:
    file: str
    media: str = "image"  # image | video
    kind: str = "custom"  # custom | library | web | placeholder
    role: str = "visual"  # visual: hình chính của cảnh | overlay: lồng suốt cảnh | sticker: bật ra theo câu
    position: int = 0
    style: str = "cover"  # cover | frame | exact (xem pipeline._style_for)
    library_id: str | None = None
    query: str | None = None
    exists: bool = True
    # Siêu dữ liệu của hình/clip AI đã tải về (ghi công, tiêu đề, hashtag, có phải meme): để ghim lại đúng hình khi dựng lại
    title: str = ""
    hashtags: list[str] = field(default_factory=list)
    meme: bool = False
    credit: dict | None = None


@dataclass
class LineRecord:
    """Một câu thoại có diễn xuất (Đạo diễn AI): giây trong file giọng của cảnh + file riêng của câu."""
    index: int
    text: str
    mood: str = "neutral"
    voice: str = "main"
    start: float | None = None
    end: float | None = None
    file: str | None = None


@dataclass
class AudioRecord:
    file: str
    duration: float = 0.0  # giây của file giọng (chưa kể khoảng lặng đầu/cuối cảnh)
    words: str | None = None  # file thời điểm từng từ (<giọng>.words.json), phụ đề dựa vào đây
    lines: list[LineRecord] = field(default_factory=list)
    exists: bool = True


@dataclass
class SceneRecord:
    index: int
    key: str  # intro | step_NN | outro (khóa file giọng)
    step: int | None = None  # bước của kịch bản (từ 1), None: mở đầu/lời kết
    heading: str = ""
    narration: str = ""
    start: float = 0.0  # giây trong video
    duration: float = 0.0
    transition_in: str | None = None  # kiểu chuyển cảnh từ cảnh trước vào cảnh này
    motion: str | None = None
    audio: AudioRecord | None = None
    visuals: list[VisualRecord] = field(default_factory=list)  # hình chính, theo thứ tự
    extras: list[VisualRecord] = field(default_factory=list)  # overlay/sticker của bước
    code: str | None = None  # code ManimGL của cảnh
    code_clip: str | None = None  # clip đã dựng từ code (lần dựng gần nhất)


@dataclass
class Project:
    schema: int
    origin: str  # recorded: chụp lúc job xong | reconstructed: dựng lại từ file của job cũ
    work_dir: str
    title: str
    description: str = ""
    hashtags: list[str] = field(default_factory=list)
    options: dict = field(default_factory=dict)  # tóm tắt tùy chọn: renderer, độ phân giải, giọng, phong cách...
    spec: dict | None = None  # spec.json nguyên bản của job (nếu có)
    script: dict = field(default_factory=dict)
    video: dict = field(default_factory=dict)  # file, thumbnail, duration, width, height, exists
    timeline: dict = field(default_factory=dict)  # total, transition, fps, matches_video
    scenes: list[SceneRecord] = field(default_factory=list)
    music: dict | None = None
    fingerprint: str = ""
    problems: list[str] = field(default_factory=list)

    def files(self):
        """(vai trò, đường dẫn tuyệt đối, có trên đĩa không) của mọi file project dựa vào."""
        for scene in self.scenes:
            if scene.audio:
                yield "audio", scene.audio.file, scene.audio.exists
                for line in scene.audio.lines:
                    if line.file:
                        yield "line", line.file, Path(line.file).exists()
            for v in [*scene.visuals, *scene.extras]:
                yield v.role, v.file, v.exists
            if scene.code_clip:
                yield "code_clip", scene.code_clip, Path(scene.code_clip).exists()
        if self.music and self.music.get("file"):
            yield "music", self.music["file"], Path(self.music["file"]).exists()
        if self.video.get("file"):
            yield "video", self.video["file"], bool(self.video.get("exists"))

    def to_dict(self, relative_to: Path | None = None) -> dict:
        data = asdict(self)
        if relative_to is not None:
            for key in ("scenes", "video", "music"):
                data[key] = _walk(data[key], lambda p: _relative(p, relative_to))
        return data

    @classmethod
    def from_dict(cls, data: dict, base: Path | None = None) -> "Project":
        data = dict(data)
        if base is not None:
            for key in ("scenes", "video", "music"):
                data[key] = _walk(data.get(key), lambda p: _absolute(p, base))
        scenes = [_scene_from(s) for s in data.pop("scenes", [])]
        names = {f.name for f in fields(cls)}
        return cls(scenes=scenes, **{k: v for k, v in data.items() if k in names})


def _pick(cls, data: dict) -> dict:
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in data.items() if k in names}


def _scene_from(data: dict) -> SceneRecord:
    audio = data.get("audio")
    if audio:
        audio = AudioRecord(**{**_pick(AudioRecord, audio), "lines": [LineRecord(**_pick(LineRecord, l))
                                                                      for l in audio.get("lines") or []]})
    return SceneRecord(**{
        **_pick(SceneRecord, data), "audio": audio,
        "visuals": [VisualRecord(**_pick(VisualRecord, v)) for v in data.get("visuals") or []],
        "extras": [VisualRecord(**_pick(VisualRecord, v)) for v in data.get("extras") or []],
    })


def _walk(value, fn):
    """Áp `fn` lên mọi giá trị chuỗi ở khóa đường dẫn (_PATH_KEYS), đi sâu vào dict/list."""
    if isinstance(value, dict):
        return {k: (fn(v) if k in _PATH_KEYS and isinstance(v, str) else _walk(v, fn)) for k, v in value.items()}
    if isinstance(value, list):
        return [_walk(v, fn) for v in value]
    return value


def _relative(path: str, base: Path) -> str:
    try:
        return Path(path).resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path  # ngoài thư mục job (thư viện Assets...): giữ tuyệt đối


def _absolute(path: str, base: Path) -> str:
    p = Path(path)
    return str(p if p.is_absolute() else (base / p).resolve())


# ===== Dựng lại từ file của job =====


def _locate(path: str, work_dir: Path) -> str:
    """Đường dẫn ghi lúc dựng còn đúng thì giữ; không thì tìm lại trong thư mục data hiện tại. Thư mục data đã chép sang máy/chỗ
    khác (vd job làm trên Windows: C:\\...\\data\\jobs\\<id>\\images\\a.jpg) thì file nằm dưới jobs/<id>/ hoặc media/ của
    data đang mở (cấu trúc data/jobs/<id> và data/media)."""
    if Path(path).exists():
        return path
    flat = path.replace("\\", "/")
    data_dir = work_dir.parent.parent
    for marker, root in ((f"/jobs/{work_dir.name}/", work_dir), ("/media/", data_dir / "media")):
        at = flat.find(marker)
        if at >= 0:
            moved = root / flat[at + len(marker):]
            if moved.exists():
                return str(moved)
    return path


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _fingerprint(work_dir: Path) -> str:
    h = hashlib.sha1()
    for name in ("script.json", "spec.json"):
        try:
            h.update((work_dir / name).read_bytes())
        except OSError:
            h.update(b"-")
        h.update(b"\0")
    return h.hexdigest()[:16]


def _newest(paths) -> Path | None:
    paths = list(paths)
    return max(paths, key=lambda p: p.stat().st_mtime_ns) if paths else None


def _scan(directory: Path, pattern: re.Pattern, group: str) -> dict[str, list[Path]]:
    found: dict[str, list[Path]] = {}
    if directory.is_dir():
        for f in sorted(directory.iterdir()):
            m = pattern.match(f.name)
            if m:
                found.setdefault(m.group(group), []).append(f)
    return found


def _style(spec: dict | None):
    from .style import Style

    raw = (spec or {}).get("style") or {}
    try:
        return Style(pacing=raw.get("pacing") or "normal", transition=raw.get("transition") or "mix")
    except ValueError:
        return Style()


def _audio_record(audio_file: Path, lines: list[dict], line_files: list[Path], duration: float) -> AudioRecord:
    from .delivery import load_line_times

    record = AudioRecord(str(audio_file), round(duration, 3))
    words = audio_file.with_suffix(".words.json")
    if words.exists():
        record.words = str(words)
    times = load_line_times(audio_file) or []
    by_index: dict[int, list[Path]] = {}
    for f in line_files:
        by_index.setdefault(int(_LINE.match(f.name).group("n")), []).append(f)
    for j, line in enumerate(lines):
        t = times[j] if j < len(times) else {}
        file = _newest(by_index.get(j + 1, []))
        record.lines.append(LineRecord(
            j, line["text"], line.get("mood") or "neutral", line.get("voice") or "main",
            t.get("start"), t.get("end"), str(file) if file else None,
        ))
    return record


def reconstruct(work_dir: Path, video: Path | None = None, origin: str = "reconstructed", spec: dict | None = None) -> Project:
    """Dựng Project từ các file một job để lại trong `work_dir`. `video`: file video đã xuất (web cất nó ở nơi khác); `spec`:
    spec của job nếu thư mục không có spec.json (chạy job từ file spec ở chỗ khác)."""
    from .llm import Script, acted, parse_script
    from .pipeline import Options, _style_for, motion_for
    from .probe import video_info
    from .video_builder import AUDIO_RATE, Scene, Segment, plan_timeline

    work_dir = Path(work_dir).resolve()
    if not work_dir.is_dir():
        raise ProjectError(f"Không có thư mục {work_dir}")
    spec = spec or _read_json(work_dir / "spec.json")
    result = _read_json(work_dir / "result.json") or {}
    script_file = work_dir / "script.json"
    if script_file.exists():
        script = Script.load(script_file)
    elif result.get("script"):
        script = parse_script(result["script"], default_title="video")
    else:
        raise ProjectError(f"{work_dir} không có script.json: job chưa tới bước có kịch bản")

    spec_dict = spec or {}
    style = _style(spec)
    cta = bool(((spec_dict.get("style") or {}).get("cta") or "").strip())
    opts = Options(image_style=spec_dict.get("image_style") or "auto")
    director = script.format == "director"
    problems: list[str] = []

    # --- hình/clip từng bước (result.json ghi lại đúng những gì pipeline đã chọn)
    steps_visuals: list[list[dict]] = [[] for _ in script.steps]
    steps_extras: list[list[dict]] = [[] for _ in script.steps]
    for img in result.get("images") or []:
        n = int(img.get("step") or 0) - 1
        if 0 <= n < len(script.steps):
            (steps_visuals if img.get("role", "visual") == "visual" else steps_extras)[n].append(img)
    for group in steps_visuals:
        group.sort(key=lambda i: i.get("position") or 0)

    def visual(img: dict) -> VisualRecord:
        from .pipeline import StepImage

        file = _locate(img["path"], work_dir)
        style_name = _style_for(StepImage(0, Path(file), img.get("kind") or "custom"), opts)
        return VisualRecord(
            file, img.get("media") or "image", img.get("kind") or "custom", img.get("role") or "visual",
            img.get("position") or 0, style_name, img.get("library_id"), img.get("query"), Path(file).exists(),
            img.get("title") or "", list(img.get("hashtags") or []), bool(img.get("meme")), img.get("credit"),
        )

    # Mở đầu/kết của kịch bản cổ điển: một ảnh tĩnh, hoặc montage cắt nhanh từ clip của các bước nếu có clip
    has_clips = any(i.get("media") == "video" for g in steps_visuals for i in g)
    first = [g for g in steps_visuals if g]
    intro_imgs = [g[0] for g in steps_visuals[:4] if g] if has_clips else (steps_visuals[0][:1] if steps_visuals else [])
    outro_imgs = [g[-1] for g in steps_visuals[-3:] if g] if has_clips else (steps_visuals[-1][-1:] if first else [])

    # --- danh sách cảnh theo đúng thứ tự pipeline.run dựng
    plan: list[tuple[str, int | None, str, list[dict], list[dict]]] = []  # (khóa, bước, lời, câu diễn xuất, hình)
    if director:
        for i, step in enumerate(script.steps):
            plan.append((f"step_{i + 1:02d}", i, step.narration, step.acted_lines(), steps_visuals[i]))
    else:
        plan.append(("intro", None, script.intro, acted(script.intro_lines, script.intro), intro_imgs))
        for i, step in enumerate(script.steps):
            plan.append((f"step_{i + 1:02d}", i, step.narration, step.acted_lines(), steps_visuals[i]))
        if script.outro or cta:
            plan.append(("outro", None, script.outro, acted(script.outro_lines, script.outro), outro_imgs))

    audio_files = _scan(work_dir / "audio", _AUDIO, "key")
    line_files = _scan(work_dir / "audio", _LINE, "key")
    code_clips = _scan(work_dir / "manim_code", _CLIP, "n")
    renderer = spec_dict.get("renderer") or "classic"

    scenes: list[Scene] = []
    drafts: list[SceneRecord] = []
    for index, (key, step_i, narration, lines, imgs) in enumerate(plan):
        step = script.steps[step_i] if step_i is not None else None
        audio_path = _newest(audio_files.get(key, []))
        clip = None
        if step and step.manim_code and renderer == "manim":
            clip = _newest(code_clips.get(f"{index + 1:02d}", []))
        record = SceneRecord(
            index, key, step_i + 1 if step_i is not None else None, step.heading if step else "", narration,
            motion=motion_for(step, step_i) if step else None, visuals=[visual(i) for i in imgs],
            extras=[visual(i) for i in steps_extras[step_i]] if step_i is not None else [],
            code=step.manim_code if step and renderer == "manim" else None, code_clip=str(clip) if clip else None,
        )
        if audio_path:
            record.audio = AudioRecord(str(audio_path))  # thời lượng và câu điền sau khi có timeline
        elif narration:
            problems.append(f"cảnh {index + 1} ({key}): không thấy file giọng trong audio/")
        drafts.append(record)
        segments = [Segment(clip, "video", "exact")] if clip else [Segment(Path(v.file), v.media) for v in record.visuals]
        scenes.append(Scene(segments, audio_path, narration, motion=record.motion))

    # --- thời điểm từng cảnh: đúng hàm renderer dùng
    timeline = plan_timeline(scenes, style)
    for i, record in enumerate(drafts):
        record.start = round(timeline.starts[i], 3)
        record.duration = round(timeline.durations[i], 3)
        record.transition_in = timeline.kinds[i - 1] if i > 0 else None
        if record.audio:
            speech = timeline.speeches[i]
            record.audio = _audio_record(
                Path(record.audio.file), plan[i][3], line_files.get(plan[i][0], []),
                len(speech) / AUDIO_RATE if speech is not None else 0.0)

    # --- video đã xuất
    video_data = result.get("video") or {}
    candidates = [video, _locate(video_data["path"], work_dir) if video_data.get("path") else None, work_dir / "video.mp4"]
    video_file = next((Path(c).resolve() for c in candidates if c and Path(c).is_file()), None)
    thumbnail = _locate(video_data["thumbnail"], work_dir) if video_data.get("thumbnail") else None
    info = {"file": str(video_file) if video_file else None, "exists": bool(video_file),
            "thumbnail": thumbnail if thumbnail and Path(thumbnail).exists() else None,
            "duration": video_data.get("duration"), "width": video_data.get("width"), "height": video_data.get("height")}
    if video_file:
        try:
            probed = video_info(video_file)
            info.update(duration=probed["duration"], width=probed.get("width"), height=probed.get("height"))
        except (ValueError, OSError):
            problems.append(f"không đọc được video {video_file}")
    expected = info["duration"]
    matches = None if expected is None else abs(timeline.total - float(expected)) <= DURATION_TOLERANCE
    if matches is False:
        problems.append(f"tổng thời lượng dựng lại {timeline.total:.2f}s khác video đã xuất {float(expected):.2f}s: file giọng "
                        f"hoặc kịch bản có thể không còn như lúc dựng")

    music = _locate(spec_dict["music"], work_dir) if spec_dict.get("music") else None
    project = Project(
        schema=SCHEMA, origin=origin, work_dir=str(work_dir), title=script.title,
        description=script.description or script.intro, hashtags=list(script.hashtags), spec=spec,
        options={k: spec_dict.get(k) for k in (
            "renderer", "resolution", "aspect", "language", "voice", "voice2", "rate", "pitch", "voice_effect", "video_type",
            "image_style", "director") if spec_dict.get(k) is not None} | {"style": spec_dict.get("style") or {}},
        script=script.to_dict(), video=info,
        timeline={"total": round(timeline.total, 3), "transition": round(timeline.transition, 3), "fps": 30,
                  "matches_video": matches},
        scenes=drafts, music={"file": music, "volume": spec_dict.get("music_volume")} if music else None,
        fingerprint=_fingerprint(work_dir), problems=problems,
    )
    for role, file, exists in project.files():
        if not exists and role != "video":
            problems.append(f"thiếu file {role}: {file}")
    return project


# ===== Lưu / mở =====


def save(project: Project, work_dir: Path | None = None) -> Path:
    work_dir = Path(work_dir or project.work_dir)
    path = work_dir / FILE
    path.write_text(json.dumps(project.to_dict(relative_to=work_dir), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def snapshot(work_dir: Path, video: Path | None = None, origin: str = "recorded", spec: dict | None = None) -> Path:
    """Chụp project của job vừa xong vào <work_dir>/project.json (job.py gọi; lỗi ở đây không được làm hỏng job)."""
    return save(reconstruct(work_dir, video, origin, spec), work_dir)


def load_project(path: Path, video: Path | None = None, rebuild: bool = False) -> Project:
    """Mở project từ thư mục job (hoặc file project.json). Dùng bản chụp nếu còn khớp script.json/spec.json, không thì dựng
    lại từ file. `video`: file video đã xuất nếu nó không còn nằm trong thư mục job. `rebuild`: bỏ qua bản chụp."""
    path = Path(path)
    work_dir = path.parent if path.is_file() else path
    snap = _read_json(work_dir / FILE)
    if snap and not rebuild and snap.get("schema") == SCHEMA and snap.get("fingerprint") == _fingerprint(work_dir.resolve()):
        project = Project.from_dict(snap, work_dir.resolve())
        project.work_dir = str(work_dir.resolve())
        _refresh(project, video)
        return project
    return reconstruct(work_dir, video)


def _refresh(project: Project, video: Path | None) -> None:
    """Cập nhật cờ "có trên đĩa" của bản chụp (file có thể đã bị xóa/di chuyển sau khi chụp)."""
    for scene in project.scenes:
        if scene.audio:
            scene.audio.exists = Path(scene.audio.file).exists()
        for v in [*scene.visuals, *scene.extras]:
            v.exists = Path(v.file).exists()
    if video and Path(video).is_file():
        project.video.update(file=str(Path(video).resolve()), exists=True)
    elif project.video.get("file"):
        project.video["exists"] = Path(project.video["file"]).exists()
    kept = [p for p in project.problems if not p.startswith("thiếu file")]
    project.problems = kept + [f"thiếu file {role}: {file}" for role, file, exists in project.files()
                               if not exists and role != "video"]


def describe(project: Project) -> str:
    """Bản tóm tắt cho người đọc (python -m videogen project <thư mục>)."""
    v, t, o = project.video, project.timeline, project.options
    lines = [
        f"{project.title}",
        f"  nguồn: {project.origin} ({project.work_dir})",
        f"  dựng: {o.get('renderer', '?')} · {o.get('resolution', 'standard')} · {o.get('aspect', '?')} · "
        f"giọng {o.get('voice') or 'mặc định'} · {o.get('language', '')}".rstrip(" ·"),
        f"  video: {v.get('file') or 'không còn file'} — {v.get('width')}x{v.get('height')}, {v.get('duration')}s"
        if v.get("exists") else f"  video: không còn file (đã ghi nhận {v.get('width')}x{v.get('height')}, {v.get('duration')}s)",
        f"  timeline dựng lại: {t.get('total')}s"
        + {True: " — khớp video", False: " — LỆCH so với video", None: ""}[t.get("matches_video")],
        "",
        f"  {'#':>2}  {'cảnh':<8} {'bắt đầu':>8} {'dài':>7}  {'giọng':<6} {'hình':<5} {'chuyển cảnh':<12} lời",
    ]
    for s in project.scenes:
        voice = "—" if not s.audio else ("ok" if s.audio.exists else "THIẾU")
        if s.audio and s.audio.lines:
            voice += f"/{len(s.audio.lines)}c"
        visuals = f"{len(s.visuals)}" + ("+code" if s.code else "")
        lines.append(f"  {s.index + 1:>2}  {s.key:<8} {s.start:>7.2f}s {s.duration:>6.2f}s  {voice:<6} {visuals:<5} "
                     f"{s.transition_in or '':<12} {s.narration[:46]}")
    if project.music:
        lines.append(f"\n  nhạc: {project.music.get('file')} (âm lượng {project.music.get('volume')})")
    if project.problems:
        lines += ["", f"  {len(project.problems)} vấn đề:"] + [f"   - {p}" for p in project.problems[:12]]
        if len(project.problems) > 12:
            lines.append(f"   ... và {len(project.problems) - 12} vấn đề nữa")
    else:
        lines += ["", "  không có vấn đề: mọi file còn đủ"]
    return "\n".join(lines)


# ===== Đổi giọng =====

VOICE_KEYS = ("language", "voice", "voice2", "voice_cast", "voice_steady", "voice_mute", "rate", "pitch", "voice_effect")


def _adopt(file: str, old_dir: Path, images_dir: Path) -> str:
    """File nằm trong thư mục job cũ thì liên kết cứng (không có thì chép) vào thư mục job mới: video mới không phụ thuộc việc
    job cũ còn hay bị xóa. File ngoài (thư viện Assets dùng chung) giữ nguyên đường dẫn."""
    import os
    import shutil

    source = Path(file)
    try:
        source.resolve().relative_to(old_dir.resolve())
    except ValueError:
        return file
    target = images_dir / source.name
    if not target.exists():
        try:
            os.link(source, target)
        except OSError:
            shutil.copy2(source, target)
    return str(target)


def revoice_spec(project: Project, work_dir: Path, voice: dict) -> tuple[dict, list[str]]:
    """Spec job (xem job.py) dựng lại video của `project` với giọng đọc khác, trong thư mục job mới `work_dir`.

    Giữ nguyên mọi thứ khác: kịch bản, tùy chọn dựng (renderer, độ phân giải, phong cách, nhạc), và đúng những hình/clip đã
    dùng (ghim vào step.visuals, không tìm lại trên mạng, không gọi AI). Chỉ giọng đọc được tạo lại; thời lượng cảnh đổi theo
    giọng mới nên hình vẽ bằng code được dựng lại cho khớp lời.

    voice: các khóa của VOICE_KEYS muốn đổi (khóa có mặt = đổi, kể cả None). Tốc độ/cao độ không nêu thì giữ mức cuối cùng của
    video cũ (gồm phần AI đã tinh chỉnh, gộp luôn vào mức cơ bản nên không bị cộng thêm lần nữa). Đổi voice/voice2 mà không nêu
    voice_cast thì bỏ dàn giọng cũ. Trả về (spec, ghi chú cho người dùng).
    """
    import copy

    if not project.spec:
        raise ProjectError("Job cũ không có spec.json nên không biết tùy chọn đã dựng video: chưa đổi giọng được")
    if not project.script.get("steps"):
        raise ProjectError("Video không có kịch bản")
    unknown = set(voice) - set(VOICE_KEYS)
    if unknown:
        raise ProjectError(f"Tùy chọn giọng không hợp lệ: {', '.join(sorted(unknown))}")
    old_dir, work_dir = Path(project.work_dir), Path(work_dir)
    images_dir = work_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    spec, script, notes = copy.deepcopy(project.spec), copy.deepcopy(project.script), []

    # Phần AI tinh chỉnh (độ lệch so với mức người dùng chọn) gộp vào tốc độ/cao độ cơ bản, đúng công thức pipeline đang dùng,
    # rồi bỏ khỏi kịch bản để không bị cộng lần nữa
    from .delivery import apply_tuning

    if script.get("voice_tuning"):
        spec["rate"], spec["pitch"] = apply_tuning(spec.get("rate") or "+0%", spec.get("pitch") or "+0Hz", script["voice_tuning"])
    script["voice_tuning"] = None

    # Hình/clip: ghim đúng những file video cũ đã dùng
    for scene in project.scenes:
        if scene.step is None:
            continue
        pinned = [
            {"path": _adopt(v.file, old_dir, images_dir), "media": v.media, "kind": v.kind, "library_id": v.library_id,
             "query": v.query, "title": v.title, "hashtags": v.hashtags, "meme": v.meme, "credit": v.credit}
            for v in scene.visuals if v.exists
        ]
        if pinned:
            script["steps"][scene.step - 1]["visuals"] = pinned
        elif scene.visuals:
            notes.append(f"cảnh {scene.index + 1}: hình cũ không còn, dựng lại bằng nguồn khác (ảnh nền nếu không có)")
    for step in script["steps"]:  # clip lồng / sticker meme của từng câu
        refs = [step.get("overlay", {}).get("ref") if step.get("overlay") else None]
        refs += [line.get("sticker") for line in step.get("lines") or []]
        for ref in refs:
            if isinstance(ref, dict) and ref.get("path"):
                ref["path"] = _adopt(_locate(ref["path"], old_dir), old_dir, images_dir)

    changed_voices = "voice" in voice or "voice2" in voice
    spec.update(voice)
    if changed_voices and "voice_cast" not in voice:
        spec["voice_cast"] = None
    if project.music:
        music = project.music.get("file")
        if music and Path(music).exists():
            spec["music"] = music
        else:
            spec["music"] = None
            notes.append("nhạc nền cũ không còn trong thư viện: video mới không có nhạc")
    for key in ("feedback", "base_script", "revoice"):
        spec.pop(key, None)
    spec.update(work_dir=str(work_dir), script=script, web_images=False, ai_voice=False, revoiced_from=str(old_dir))
    return spec, notes
