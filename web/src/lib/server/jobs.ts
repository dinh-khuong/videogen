import "server-only";
import crypto from "node:crypto";
import fs from "node:fs";
import fsp from "node:fs/promises";
import path from "node:path";
import { and, desc, eq, inArray, isNotNull, sql, type SQL } from "drizzle-orm";
import { normalizeTag } from "@/lib/hashtags";
import type { AgentEvent, JobDetail, JobInput, JobItem, JobStatus, Script } from "@/lib/types";
import {
  LEGACY_STYLE,
  LENGTHS,
  MAX_MEMES,
  MAX_TONE_CHARS,
  MAX_VISUAL_INTERVAL,
  MIN_VISUAL_INTERVAL,
  SEARCH_ENGINES,
  SOUND_EFFECT_MAX_SECONDS,
  VIDEO_TYPES,
  WRITING_STYLES,
  VOICE_EFFECTS,
  VOICE_RE,
  normalizeCast,
  normalizeStyle,
  type VideoStyle,
} from "@/lib/video-options";
import { assetFilePath, assetsForEngine, countUnanalyzed } from "./assets";
import { db } from "./db";
import { HttpError } from "./files";
import { folderExists } from "./folders";
import { JOBS_DIR } from "./paths";
import { contacts, jobs } from "./schema";
import { getVideo, getVideoDetail, videoFilePath } from "./videos";

export type JobRow = typeof jobs.$inferSelect;

export function jobDir(id: string): string {
  return path.join(JOBS_DIR, id);
}

function toItem(r: JobRow): JobItem {
  return {
    id: r.id,
    status: r.status,
    topic: r.topic,
    input: JSON.parse(r.input) as JobInput,
    progress: r.progress,
    stage: r.stage,
    message: r.message,
    error: r.error,
    videoId: r.videoId,
    contactId: r.contactId,
    createdAt: r.createdAt,
    startedAt: r.startedAt,
    finishedAt: r.finishedAt,
    durationSeconds: r.durationSeconds,
    estimatedSeconds: r.estimatedSeconds,
  };
}

export function getJobRow(id: string): JobRow | undefined {
  return db().select().from(jobs).where(eq(jobs.id, id)).get();
}

export function listJobs(query: { status?: string; limit?: number } = {}): JobItem[] {
  const filter: SQL | undefined =
    query.status === "active" ? inArray(jobs.status, ["queued", "running"]) : query.status ? eq(jobs.status, query.status as JobStatus) : undefined;
  const rows = db().select().from(jobs).where(filter).orderBy(desc(jobs.createdAt)).limit(Math.min(query.limit ?? 50, 500)).all();
  return rows.map(toItem);
}

function tailFile(file: string, maxBytes = 24_000): string {
  try {
    const fd = fs.openSync(file, "r");
    try {
      const size = fs.fstatSync(fd).size;
      const start = Math.max(0, size - maxBytes);
      const buf = Buffer.alloc(size - start);
      fs.readSync(fd, buf, 0, buf.length, start);
      const text = buf.toString("utf8");
      return start > 0 ? text.slice(text.indexOf("\n") + 1) : text;
    } finally {
      fs.closeSync(fd);
    }
  } catch {
    return "";
  }
}

const MAX_AGENT_EVENTS = 400;

/** Nhật ký của Đạo diễn AI (engine ghi mỗi dòng một sự kiện JSON). */
function readAgentEvents(id: string): AgentEvent[] {
  let text: string;
  try {
    text = fs.readFileSync(path.join(jobDir(id), "director.jsonl"), "utf8");
  } catch {
    return [];
  }
  const events: AgentEvent[] = [];
  for (const line of text.split("\n").slice(-MAX_AGENT_EVENTS)) {
    try {
      if (line.trim()) events.push(JSON.parse(line) as AgentEvent);
    } catch {
      // dòng đang ghi dở
    }
  }
  return events;
}

export function getJobDetail(id: string): JobDetail | null {
  const row = getJobRow(id);
  if (!row) return null;
  return {
    ...toItem(row),
    log: tailFile(path.join(jobDir(id), "log.txt")),
    video: row.videoId ? getVideo(row.videoId) : null,
    agent: readAgentEvents(id),
  };
}

const ASPECTS = ["16:9", "9:16", "1:1"];
/** Asset dùng làm hình trong từng bước (audio chỉ dùng làm nhạc nền) */
const VISUAL_KINDS = "image,video";
const DEFAULT_MUSIC_VOLUME = 0.12;
/** Chủ đề là prompt cho AI nên cho phép rất dài; giới hạn này chỉ để tránh vô tình dán cả tài liệu khổng lồ. */
export const MAX_TOPIC_CHARS = 30_000;
/** Khớp MAX_FEEDBACK_CHARS của engine (engine/videogen/job.py) và FEEDBACK_MAX_CHARS ở client (components/jobs.tsx). */
export const MAX_FEEDBACK_CHARS = 10_000;
/** Đạo diễn AI tự tìm trong thư viện bằng công cụ (không đưa cả thư viện vào prompt) nên nhận được nhiều asset hơn. */
const DIRECTOR_LIBRARY_LIMIT = 3000;

function validScript(script: unknown): script is Script {
  const s = script as Script;
  return (
    !!s &&
    typeof s.title === "string" &&
    Array.isArray(s.steps) &&
    s.steps.length > 0 &&
    s.steps.length <= 30 &&
    s.steps.every((st) => st && typeof st.narration === "string" && st.narration.trim().length > 0)
  );
}

/** Kiểm tra và chuẩn hóa yêu cầu tạo video từ client. */
export function validateInput(raw: Partial<JobInput>): JobInput {
  const revoiceJobId = raw.revoiceJobId ? String(raw.revoiceJobId) : null;
  if (revoiceJobId) {
    const source = getJobRow(revoiceJobId);
    if (!source?.videoId || !fs.existsSync(path.join(jobDir(revoiceJobId), "script.json"))) {
      throw new HttpError(400, "Video gốc không còn dữ liệu (thư mục job) để đổi giọng");
    }
  }
  const script = raw.script ?? null;
  if (script && !validScript(script)) throw new HttpError(400, "Kịch bản không hợp lệ: mỗi bước cần có lời bình");
  const topic = String(raw.topic ?? script?.title ?? "").trim();
  if (!topic) throw new HttpError(400, "Hãy nhập prompt video");
  if (topic.length > MAX_TOPIC_CHARS) {
    throw new HttpError(400, `Prompt dài ${topic.length.toLocaleString("vi-VN")} ký tự, tối đa ${MAX_TOPIC_CHARS.toLocaleString("vi-VN")}`);
  }
  const aspect = raw.aspect && ASPECTS.includes(raw.aspect) ? raw.aspect : "16:9";
  const layout = raw.layout === "split" ? "split" : "normal";
  const imageStyle = raw.imageStyle === "cover" || raw.imageStyle === "frame" ? raw.imageStyle : "auto";
  const libraryMode = raw.libraryMode === "auto" || raw.libraryMode === "selected" ? raw.libraryMode : "off";
  const numSteps = raw.numSteps ? Math.round(Number(raw.numSteps)) : null;
  if (numSteps !== null && !(numSteps >= 1 && numSteps <= 15)) throw new HttpError(400, "Số bước phải từ 1 đến 15");
  const rate = raw.rate?.trim() || undefined;
  if (rate && !/^[+-]\d{1,3}%$/.test(rate)) throw new HttpError(400, "Tốc độ đọc dạng +10% hoặc -5%");
  const voice = raw.voice?.trim() || undefined;
  if (voice && !VOICE_RE.test(voice)) throw new HttpError(400, "Tên giọng đọc không hợp lệ");
  const voice2 = raw.voice2?.trim() || null;
  if (voice2 && !VOICE_RE.test(voice2)) throw new HttpError(400, "Tên giọng đọc thứ hai không hợp lệ");
  const pitch = raw.pitch?.trim() || undefined;
  if (pitch && !/^[+-]\d{1,3}Hz$/.test(pitch)) throw new HttpError(400, "Cao độ giọng dạng +6Hz hoặc -6Hz");
  // Job tạo trước khi có dàn giọng (hoặc người dùng để tự động): giọng thứ hai đọc xen kẽ như cũ
  const voiceCast = normalizeCast(raw.voiceCast);
  // Job tạo trước khi có tùy chọn phong cách (hoặc API không gửi): dựng như cũ
  const style = raw.style === undefined ? LEGACY_STYLE : normalizeStyle(raw.style);
  if (style.logoId && !assetFilePath(style.logoId, "image")) throw new HttpError(400, "Không tìm thấy ảnh logo trong Assets");
  if (style.transitionSound === "asset" && (!style.transitionSoundId || !assetFilePath(style.transitionSoundId, "audio"))) {
    throw new HttpError(400, "Hãy chọn âm thanh chuyển cảnh trong Assets");
  }

  const assetIds = [...new Set((raw.assetIds ?? []).map(String))].slice(0, 30);
  if (libraryMode === "selected" && !script) {
    if (!assetIds.length) throw new HttpError(400, "Hãy chọn ít nhất một asset trong thư viện");
    const found = assetsForEngine({ ids: assetIds, kind: VISUAL_KINDS, limit: assetIds.length });
    if (found.length !== assetIds.length) throw new HttpError(400, "Một số asset đã chọn không còn trong thư viện (hoặc là audio)");
  }
  if (libraryMode === "auto" && raw.webImages === false && !script) {
    // Tắt tìm trên mạng: hình chỉ có thể đến từ thư viện, nên thư viện (trong phạm vi tag/thư mục đã chọn) phải có gì đó
    const folders = libraryFoldersOf(raw).filter(folderExists);
    const found = assetsForEngine({
      tag: libraryTagsOf(raw).join(",") || undefined,
      folders: folders.length ? folders : undefined,
      kind: VISUAL_KINDS,
      limit: 1,
    });
    if (!found.length) throw new HttpError(400, "Thư viện Assets chưa có ảnh/video nào trong phạm vi đã chọn nên không thể tắt tìm trên mạng");
  }
  const musicId = raw.musicId || null;
  if (musicId && !assetFilePath(musicId, "audio")) throw new HttpError(400, "Không tìm thấy nhạc nền trong Assets");
  const musicVolume = Math.min(Math.max(Number(raw.musicVolume ?? DEFAULT_MUSIC_VOLUME) || 0, 0.01), 1);
  const bgVideoId = layout === "split" ? raw.bgVideoId || null : null;
  if (layout === "split" && (!bgVideoId || !assetFilePath(bgVideoId, "video"))) {
    throw new HttpError(400, "Bố cục chia đôi cần chọn một video nền trong Assets");
  }
  const contactId = raw.contactId || null;
  if (contactId && !db().select({ one: sql`1` }).from(contacts).where(eq(contacts.id, contactId)).get()) {
    throw new HttpError(400, "Không tìm thấy khách hàng");
  }
  const feedback = String(raw.feedback ?? "").trim().slice(0, MAX_FEEDBACK_CHARS) || null;
  const baseJobId = feedback ? raw.baseJobId || null : null;
  if (baseJobId && !baseScript(baseJobId)) throw new HttpError(400, "Video của job gốc không còn để sửa theo góp ý");
  const director = !script && (raw.director === true || !!baseJobId);
  return {
    topic,
    numSteps: script ? null : numSteps,
    language: raw.language?.trim() || "tiếng Việt",
    voice,
    voice2: voice2 && voice2 !== voice && !voiceCast ? voice2 : null,
    voiceCast,
    voiceSteady: raw.voiceSteady === true,
    voiceMute: raw.voiceMute === true,
    rate,
    pitch,
    voiceEffect: raw.voiceEffect && Object.hasOwn(VOICE_EFFECTS, raw.voiceEffect) ? raw.voiceEffect : "none",
    // Kịch bản sửa tay không gọi AI: giọng giữ đúng như người dùng chỉnh
    aiVoice: !script && raw.aiVoice === true,
    videoType: raw.videoType && Object.hasOwn(VIDEO_TYPES, raw.videoType) ? raw.videoType : "howto",
    tone: String(raw.tone ?? "").replace(/\s+/g, " ").trim().slice(0, MAX_TONE_CHARS),
    // Kịch bản sửa tay không gọi AI viết lại: phong cách viết không có nghĩa
    writingStyle: !script && raw.writingStyle && Object.hasOwn(WRITING_STYLES, raw.writingStyle) ? raw.writingStyle : "auto",
    length: raw.length && Object.hasOwn(LENGTHS, raw.length) ? raw.length : "medium",
    style,
    // Job cũ / API không gửi: dựng như trước
    renderer: raw.renderer === "manim" ? "manim" : "classic",
    resolution: raw.resolution === "full_hd" ? "full_hd" : "standard",
    aspect: aspect as JobInput["aspect"],
    layout,
    bgVideoId,
    imageStyle,
    webImages: raw.webImages !== false,
    webMedia: raw.webMedia === "video" || raw.webMedia === "auto" ? raw.webMedia : "image",
    clipsPerStep: Math.min(Math.max(Math.round(Number(raw.clipsPerStep) || 3), 1), 6),
    visualInterval: script ? null : visualIntervalOf(raw.visualInterval),
    // Meme là của Đạo diễn AI (chọn meme, sticker, overlay); kịch bản nhanh/kịch bản sửa tay không có khái niệm này
    memeImages: director ? optionalInt(raw.memeImages, 0, MAX_MEMES, "Số ảnh meme") : null,
    memeVideos: director ? optionalInt(raw.memeVideos, 0, MAX_MEMES, "Số clip meme") : null,
    searchEngine: raw.searchEngine && Object.hasOwn(SEARCH_ENGINES, raw.searchEngine) ? raw.searchEngine : "auto",
    libraryMode: script ? "off" : libraryMode,
    libraryTags: libraryMode === "auto" ? libraryTagsOf(raw) : [],
    libraryFolders: libraryMode === "auto" ? libraryFoldersOf(raw).filter(folderExists) : [],
    assetIds: libraryMode === "selected" && !script ? assetIds : [],
    musicId,
    musicVolume: musicId ? musicVolume : undefined,
    contactId,
    script,
    sourceVideoId: raw.sourceVideoId || null,
    director,
    revoiceJobId,
    // Âm thanh thư viện là của Đạo diễn AI (gắn vào từng câu thoại); kịch bản nhanh/kịch bản sửa tay không có khái niệm này
    soundEffects: director && raw.soundEffects === true,
    feedback: director ? feedback : null,
    baseJobId: director ? baseJobId : null,
  };
}

/** Số nguyên người dùng nhập, để trống = null (hệ thống/AI tự quyết định). */
function optionalInt(value: unknown, min: number, max: number, label: string): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = Math.round(Number(value));
  if (!Number.isFinite(n) || n < min || n > max) throw new HttpError(400, `${label} phải từ ${min} đến ${max}`);
  return n;
}

/** Tần suất đổi hình (giây, tối đa một số lẻ); để trống hoặc 0 = tự động. */
function visualIntervalOf(value: unknown): number | null {
  if (value === null || value === undefined || value === "" || Number(value) === 0) return null;
  const n = Math.round(Number(value) * 10) / 10;
  if (!Number.isFinite(n) || n < MIN_VISUAL_INTERVAL || n > MAX_VISUAL_INTERVAL) {
    throw new HttpError(400, `Tần suất đổi hình phải từ ${MIN_VISUAL_INTERVAL} đến ${MAX_VISUAL_INTERVAL} giây`);
  }
  return n;
}

const MAX_LIBRARY_TAGS = 20;

/** Tag giới hạn thư viện của job (job cũ lưu một tag ở libraryTag). */
export function libraryTagsOf(input: Partial<JobInput>): string[] {
  const raw = input.libraryTags?.length ? input.libraryTags : input.libraryTag ? [input.libraryTag] : [];
  return [...new Set(raw.map((t) => normalizeTag(String(t))).filter(Boolean))].slice(0, MAX_LIBRARY_TAGS);
}

/** Thư mục giới hạn thư viện của job (tính cả thư mục con). */
export function libraryFoldersOf(input: Partial<JobInput>): string[] {
  const raw = Array.isArray(input.libraryFolders) ? input.libraryFolders : [];
  return [...new Set(raw.filter((id): id is string => typeof id === "string" && !!id))].slice(0, MAX_LIBRARY_TAGS);
}

/** Kịch bản (kèm id asset từng bước) của video do job tạo ra, dùng làm bản gốc khi sửa theo góp ý. */
function baseScript(jobId: string): Script | null {
  const row = getJobRow(jobId);
  return row?.videoId ? (getVideoDetail(row.videoId)?.script ?? null) : null;
}

/** Lấy tối đa chừng này job gần nhất đã xong để ước tính thời gian (đủ để bắt được vài job giống nhau, không chậm). */
const ESTIMATE_SAMPLE_LIMIT = 300;
/** Cần ít nhất chừng này mẫu đủ giống mới tin; không thì dùng chung cả lịch sử gần đây. */
const ESTIMATE_MIN_SIMILAR = 3;

/** Độ giống giữa hai job để ước tính thời gian: những yếu tố ảnh hưởng nhiều nhất đến thời gian dựng video. */
function similarity(a: JobInput, b: JobInput): number {
  let score = 0;
  if (!!a.director === !!b.director) score += 3;
  if (!!a.script === !!b.script) score += 2;
  if ((a.webMedia ?? "image") === (b.webMedia ?? "image")) score += 1;
  if ((a.length ?? "medium") === (b.length ?? "medium")) score += 1;
  if (Math.abs((a.numSteps ?? 6) - (b.numSteps ?? 6)) <= 2) score += 1;
  if ((a.libraryMode ?? "off") === (b.libraryMode ?? "off")) score += 1;
  return score;
}

/** Ước tính thời gian chạy (giây) cho một job mới, dựa trên thời gian thực tế của job tương tự đã chạy xong gần đây. */
export function estimateSeconds(input: JobInput): number | null {
  const rows = db()
    .select({ input: jobs.input, durationSeconds: jobs.durationSeconds })
    .from(jobs)
    .where(and(eq(jobs.status, "succeeded"), isNotNull(jobs.durationSeconds)))
    .orderBy(desc(jobs.createdAt))
    .limit(ESTIMATE_SAMPLE_LIMIT)
    .all();
  if (!rows.length) return null;

  const scored = rows.map((r) => ({ duration: r.durationSeconds!, score: similarity(JSON.parse(r.input) as JobInput, input) }));
  const bestScore = Math.max(...scored.map((s) => s.score));
  let pool = scored.filter((s) => s.score >= bestScore - 1).map((s) => s.duration);
  if (pool.length < ESTIMATE_MIN_SIMILAR) pool = scored.map((s) => s.duration);
  pool.sort((x, y) => x - y);
  // Trung vị: ít bị lệch bởi một job bất thường nhanh/chậm hơn hẳn phần còn lại
  return pool[Math.floor(pool.length / 2)];
}

export function createJob(input: JobInput): JobItem {
  const id = crypto.randomUUID();
  db()
    .insert(jobs)
    .values({ id, topic: input.topic, input: JSON.stringify(input), contactId: input.contactId ?? null, message: "Đang chờ", estimatedSeconds: estimateSeconds(input) })
    .run();
  return toItem(getJobRow(id)!);
}

/** Các trường giọng đọc của spec (khớp engine project.VOICE_KEYS). */
function voiceSpec(input: JobInput): Record<string, unknown> {
  return {
    language: input.language,
    voice: input.voice ?? null,
    voice2: input.voice2 ?? null,
    voice_cast: input.voiceCast
      ? {
          count: input.voiceCast.count,
          switch: input.voiceCast.switchBy,
          main_name: input.voiceCast.mainName,
          voices: input.voiceCast.extra,
        }
      : null,
    voice_steady: input.voiceSteady === true,
    voice_mute: input.voiceMute === true || input.videoType === "mute",
    rate: input.rate ?? null,
    pitch: input.pitch ?? null,
    voice_effect: input.voiceEffect ?? "none",
  };
}

/**
 * Spec đổi giọng: chỉ gồm yêu cầu (thư mục job cũ + giọng mới). Engine mở project của video cũ và dựng spec thật từ đó: kịch bản,
 * tùy chọn dựng và hình/clip giữ nguyên (xem engine/videogen/job.py revoice_request).
 */
function revoiceSpec(row: JobRow, input: JobInput): Record<string, unknown> {
  const source = getJobRow(input.revoiceJobId!);
  const video = source?.videoId ? videoFilePath(source.videoId) : null;
  return {
    work_dir: jobDir(row.id),
    topic: input.topic,
    revoice: { from: jobDir(input.revoiceJobId!), ...(video ? { video } : {}) },
    ...voiceSpec(input),
  };
}

/** Spec JSON cho `python -m videogen job` (xem engine/videogen/job.py). Dựng lúc chạy để dùng dữ liệu mới nhất. */
export function buildSpec(row: JobRow): Record<string, unknown> {
  const input = JSON.parse(row.input) as JobInput;
  if (input.revoiceJobId) return revoiceSpec(row, input);
  const spec: Record<string, unknown> = {
    work_dir: jobDir(row.id),
    topic: input.topic,
    num_steps: input.numSteps ?? null,
    ...voiceSpec(input),
    renderer: input.renderer ?? "classic",
    resolution: input.resolution ?? "standard",
    ai_voice: input.aiVoice === true,
    video_type: input.videoType ?? "howto",
    tone: input.tone ?? "",
    writing_style: input.writingStyle ?? "auto",
    length: input.length ?? "medium",
    aspect: input.layout === "split" ? "9:16" : input.aspect,
    image_style: input.imageStyle,
    web_images: input.webImages,
    web_media: input.webMedia ?? "image",
    clips_per_step: input.clipsPerStep ?? 3,
    visual_interval: input.visualInterval ?? 0,
    meme_images: input.memeImages ?? null,
    meme_videos: input.memeVideos ?? null,
    search_engine: input.searchEngine ?? "auto",
    library_mode: input.libraryMode,
    library: [],
  };
  const style = input.style ?? LEGACY_STYLE;
  let logo: string | null = null;
  if (style.logoId) {
    logo = assetFilePath(style.logoId, "image");
    if (!logo || !fs.existsSync(/* turbopackIgnore: true */ logo)) throw new Error("Ảnh logo đã bị xóa khỏi Assets");
  }
  let transitionFile: string | null = null;
  if (style.transitionSound === "asset" && style.transitionSoundId) {
    transitionFile = assetFilePath(style.transitionSoundId, "audio");
    if (!transitionFile || !fs.existsSync(/* turbopackIgnore: true */ transitionFile)) throw new Error("Âm thanh chuyển cảnh đã bị xóa khỏi Assets");
  }
  spec.style = {
    pacing: style.pacing,
    transition: style.transition,
    subtitle_style: style.subtitleStyle,
    color_filter: style.colorFilter,
    accent: style.accent,
    progress_bar: style.progressBar,
    sfx: style.sfx,
    // Job cũ không có: như trước (tiếng “vút” theo sfx)
    transition_sound: style.transitionSound ?? "default",
    transition_sound_file: transitionFile,
    logo,
    cta: style.cta,
  };
  if (input.layout === "split" && input.bgVideoId) {
    const bg = assetFilePath(input.bgVideoId, "video");
    if (!bg || !fs.existsSync(bg)) throw new Error("Video nền đã bị xóa khỏi Assets");
    spec.bg_video = bg;
  }
  if (input.musicId) {
    const music = assetFilePath(input.musicId, "audio");
    if (!music || !fs.existsSync(music)) throw new Error("Nhạc nền đã bị xóa khỏi Assets");
    spec.music = music;
    spec.music_volume = input.musicVolume ?? DEFAULT_MUSIC_VOLUME;
  }
  if (input.director) {
    spec.director = true;
    const base = input.baseJobId ? baseScript(input.baseJobId) : null;
    if (base && input.feedback) {
      spec.feedback = input.feedback;
      spec.base_script = base;
    }
  }
  if (input.script) {
    // Render lại: asset từng bước lấy theo library_image (id asset thư viện), clip lồng và sticker meme của câu thoại
    const ids = input.script.steps
      .flatMap((s) => [s.library_image, ...(s.extra_assets ?? []), ...extraIds(s)])
      .filter((x): x is string => !!x);
    spec.script = { ...input.script, steps: input.script.steps.map((s) => ({ ...s, image: null })) };
    spec.library = assetsForEngine({ ids, kind: VISUAL_KINDS, limit: ids.length || 1 });
    spec.library_mode = "auto";
  } else if (input.libraryMode === "selected") {
    const ids = selectedAssetIds(input);
    const assets = assetsForEngine({ ids, kind: VISUAL_KINDS, limit: 30 });
    const order = new Map(ids.map((id, i) => [id, i]));
    spec.library = assets.sort((a, b) => (order.get(a.id) ?? 0) - (order.get(b.id) ?? 0));
  } else if (input.libraryMode === "auto") {
    // AI tự chọn: chỉ đưa asset có thông tin (mô tả, tag, tóm tắt AI hoặc chữ đọc được); engine lọc tiếp theo chủ đề.
    // Tắt tìm trên mạng thì thư viện là nguồn hình duy nhất: asset chưa có thông tin vẫn tốt hơn nền chữ
    const limit = input.director ? DIRECTOR_LIBRARY_LIMIT : 300;
    const folders = libraryFoldersOf(input);
    spec.library = assetsForEngine({
      tag: libraryTagsOf(input).join(",") || undefined,
      folders: folders.length ? folders : undefined,
      kind: VISUAL_KINDS,
      limit,
    }).filter(
      (a) => !input.webImages || a.description.trim() || a.tags.length || a.summary.trim() || a.ocr_text.trim(),
    );
  }
  spec.sounds = soundsForEngine(input, spec.base_script as Script | undefined);
  spec.transition_sounds = transitionSoundsForEngine(input, style, spec.base_script as Script | undefined);
  const base = spec.base_script as Script | undefined;
  if (base) {
    // Bản gốc khi sửa theo góp ý có thể dùng asset ngoài phạm vi thư viện của lần này
    const library = spec.library as ReturnType<typeof assetsForEngine>;
    const baseIds = base.steps.flatMap((s) => [s.library_image, ...(s.extra_assets ?? []), ...extraIds(s)]);
    const missing = [...new Set(baseIds.filter((x): x is string => !!x && !library.some((a) => a.id === x)))];
    if (missing.length) library.push(...assetsForEngine({ ids: missing, kind: VISUAL_KINDS, limit: missing.length }));
  }
  return spec;
}

/**
 * Âm thanh ngắn trong Assets để Đạo diễn AI gắn vào câu thoại (không tính nhạc nền đã chọn). Render lại từ kịch bản (sửa tay,
 * hoặc bản gốc khi sửa theo góp ý) cần đúng những âm thanh kịch bản đã dùng, kể cả khi chúng không còn trong phạm vi lần này.
 */
function soundsForEngine(input: JobInput, base: Script | undefined): ReturnType<typeof assetsForEngine> {
  const pool = input.director && input.soundEffects
    ? assetsForEngine({ kind: "audio", maxDuration: SOUND_EFFECT_MAX_SECONDS, limit: DIRECTOR_LIBRARY_LIMIT }).filter((a) => a.id !== input.musicId)
    : [];
  const script = input.script ?? base;
  const used = [...new Set((script?.steps ?? []).flatMap((s) => (s.lines ?? []).map((l) => l.sound)).filter((x): x is string => !!x))];
  const missing = used.filter((id) => !pool.some((a) => a.id === id));
  return missing.length ? [...pool, ...assetsForEngine({ ids: missing, kind: "audio", limit: missing.length })] : pool;
}

/**
 * Âm thanh ngắn trong Assets để chọn làm tiếng chuyển cảnh khi người dùng để AI/thư viện chọn (engine lọc tiếp những tiếng trông
 * như tiếng chuyển cảnh). Kịch bản có sẵn cần đúng những tiếng nó đã chọn.
 */
function transitionSoundsForEngine(input: JobInput, style: VideoStyle, base: Script | undefined): ReturnType<typeof assetsForEngine> {
  if (style.transitionSound !== "auto") return [];
  const pool = assetsForEngine({ kind: "audio", maxDuration: SOUND_EFFECT_MAX_SECONDS, limit: DIRECTOR_LIBRARY_LIMIT }).filter((a) => a.id !== input.musicId);
  const script = input.script ?? base;
  const used = [...new Set((script?.steps ?? []).map((s) => s.transition_sound).filter((x): x is string => !!x))];
  const missing = used.filter((id) => !pool.some((a) => a.id === id));
  // Tên tiếng có sẵn (whoosh...) không phải id asset: tìm không ra thì thôi
  return missing.length ? [...pool, ...assetsForEngine({ ids: missing, kind: "audio", limit: missing.length })] : pool;
}

/** Asset thư viện ngoài hình chính của bước: clip/ảnh lồng suốt cảnh và sticker meme (ảnh/clip) của câu thoại. */
function extraIds(step: Script["steps"][number]): string[] {
  const stickers = (step.lines ?? []).flatMap((l) => (l.sticker && "asset" in l.sticker ? [l.sticker.asset] : []));
  const overlay = step.overlay?.ref && "asset" in step.overlay.ref ? [step.overlay.ref.asset] : [];
  return [...overlay, ...stickers];
}

function selectedAssetIds(input: JobInput): string[] {
  return input.assetIds?.length ? input.assetIds : (input.imageIds ?? []);
}

/** Job chờ tối đa chừng này để asset liên quan được phân tích xong (đọc chữ + tóm tắt) trước khi viết kịch bản. */
const ANALYSIS_WAIT_MS = 3 * 60_000;

/** Job có nên chờ phân tích asset không (chỉ khi AI cần đọc thông tin asset để viết kịch bản). */
export function waitsForAnalysis(row: JobRow): boolean {
  if (Date.now() - Date.parse(row.createdAt) > ANALYSIS_WAIT_MS) return false;
  const input = JSON.parse(row.input) as JobInput;
  if (input.script) return false;
  if (input.libraryMode === "selected") return countUnanalyzed({ ids: selectedAssetIds(input) }) > 0;
  if (input.libraryMode === "auto") {
    return countUnanalyzed({ tag: libraryTagsOf(input).join(",") || null, folders: libraryFoldersOf(input) }) > 0;
  }
  return false;
}

export async function deleteJob(id: string): Promise<boolean> {
  const row = getJobRow(id);
  if (!row) return false;
  if (row.status === "running" || row.status === "queued") throw new HttpError(409, "Hãy hủy job trước khi xóa");
  db().delete(jobs).where(eq(jobs.id, id)).run();
  await fsp.rm(jobDir(id), { recursive: true, force: true });
  return true;
}

export function updateJob(id: string, fields: Partial<Omit<JobRow, "id">>): void {
  if (!Object.keys(fields).length) return;
  // Trường để undefined được ghi thành NULL (Drizzle mặc định bỏ qua undefined)
  const values = Object.fromEntries(Object.entries(fields).map(([key, value]) => [key, value ?? null]));
  db().update(jobs).set(values).where(eq(jobs.id, id)).run();
}
