import type { TokenProvider } from "./token-providers";
import type { Renderer, Resolution, SearchEngine, VideoLength, VideoStyle, VideoType, VoiceCast, VoiceEffect, WritingStyle } from "./video-options";

// Kiểu dữ liệu dùng chung giữa API (server) và giao diện (client).

export type AssetKind = "image" | "video" | "audio";
export type AnalysisStatus = "pending" | "running" | "done" | "failed";

/** Asset: ảnh, video hoặc audio của người dùng (hoặc ảnh tìm trên mạng) dùng để ghép vào video. */
export type AssetItem = {
  id: string;
  kind: AssetKind;
  url: string;
  thumbUrl: string | null;
  title: string;
  description: string;
  tags: string[];
  source: string;
  sourceUrl: string | null;
  width: number | null;
  height: number | null;
  duration: number | null;
  sizeBytes: number | null;
  usedIn: number;
  /** Chữ đọc được trong asset (OCR, đã được AI sửa lỗi) */
  ocrText: string;
  /** Tóm tắt nội dung do AI viết, dùng để AI chọn asset khi tạo video */
  aiSummary: string;
  aiTags: string[];
  analysisStatus: AnalysisStatus;
  analysisError: string | null;
  analyzedAt: string | null;
  /** Thư mục chứa asset, null = chưa phân loại */
  folderId: string | null;
  createdAt: string;
  /** Lần cuối được chọn cho một job hoặc dùng trong video của bạn; chỉ có khi lấy danh sách với sort=recent */
  lastUsedAt: string | null;
};

/** Màu thư mục (giống Drive) */
export const FOLDER_COLORS = {
  gray: "#8c8c96",
  red: "#e5484d",
  orange: "#f76b15",
  amber: "#f5a524",
  green: "#30a46c",
  teal: "#12a594",
  blue: "#3e7bfa",
  violet: "#8e4ec6",
  pink: "#d6409f",
} as const;
export type FolderColor = keyof typeof FOLDER_COLORS;

export type AssetFolder = {
  id: string;
  name: string;
  /** Thư mục cha, null = nằm ở gốc thư viện */
  parentId: string | null;
  color: FolderColor | null;
  starred: boolean;
  /** Số asset nằm trực tiếp trong thư mục */
  assetCount: number;
  /** Số asset tính cả thư mục con */
  totalAssets: number;
  /** Dung lượng asset tính cả thư mục con (byte) */
  totalBytes: number;
  createdAt: string;
  updatedAt: string;
};

export type FolderList = {
  items: AssetFolder[];
  /** Số asset nằm ở gốc (chưa thuộc thư mục nào) */
  unfiled: number;
  /** Tổng số asset và dung lượng của cả thư viện */
  totalAssets: number;
  totalBytes: number;
};

export type VideoItem = {
  id: string;
  url: string;
  thumbUrl: string | null;
  title: string;
  description: string;
  tags: string[];
  kind: "generated";
  duration: number | null;
  width: number | null;
  height: number | null;
  sizeBytes: number | null;
  jobId: string | null;
  createdAt: string;
};

export type ScriptStep = {
  heading: string;
  narration: string;
  image_queries: string[];
  image?: string | null;
  hashtags?: string[];
  /** id asset (ảnh/video) trong thư viện dùng cho bước này */
  library_image?: string | null;
  /** asset ghép nối tiếp sau library_image (vd thêm clip video) */
  extra_assets?: string[];
  media?: "video" | "image" | null;
  /** Câu thoại có diễn xuất (Đạo diễn AI): mỗi câu một cảm xúc, giọng, hiệu ứng meme. Chỉ dùng khi ghép lại bằng narration. */
  lines?: ScriptLine[];
  /** Hình do Đạo diễn AI chọn (asset thư viện hoặc file đã tải về), theo thứ tự */
  visuals?: ({ asset: string } | { path: string; media?: "image" | "video" })[];
  /** Chữ meme phủ trên hình suốt cảnh */
  meme?: { top: string; bottom: string } | null;
  title_card?: boolean;
  /** Clip (hoặc ảnh) lồng trên hình nền suốt cảnh, ở một góc khung */
  overlay?: { ref: { asset: string } | { path: string; media?: "image" | "video" }; position: "br" | "bl" | "tr" | "tl" | "center" } | null;
  /** Chuyển động ảnh của cảnh (vd zoom_in, pan_left, still); bỏ trống: theo cảm xúc câu thoại */
  motion?: string | null;
  /** Tiếng khi chuyển vào cảnh này (Đạo diễn AI chọn khi tiếng chuyển cảnh là "AI chọn"): tên tiếng có sẵn hoặc id âm thanh trong Assets */
  transition_sound?: string | null;
  /** Code ManimGL (thân construct) Đạo diễn AI viết để vẽ hình cảnh khi dựng bằng ManimGL; dựng cổ điển thì dùng hình như thường */
  manim_code?: string | null;
};

export type ScriptLine = {
  text: string;
  mood: string;
  /** người nói: bỏ trống = giọng chính / nhân vật 1; second/third/fourth = nhân vật 2/3/4 */
  voice?: "second" | "third" | "fourth";
  sfx?: string;
  /** id asset audio (âm thanh ngắn trong Assets) phát khi bắt đầu câu */
  sound?: string;
  camera?: string;
  sticker?: { asset: string } | { path: string; media?: "image" | "video" };
  pop_text?: string;
};

/** AI tinh chỉnh giọng chung của video (cộng vào cài đặt người dùng). base/final do engine ghi lúc dựng. */
export type VoiceTuning = {
  /** Hz cộng thêm */
  pitch: number;
  /** % cộng thêm */
  rate: number;
  reason: string;
  base_rate?: string;
  base_pitch?: string;
  /** mức thật sự dùng trong video, vd "-2Hz" */
  final_rate?: string;
  final_pitch?: string;
};

export type Script = {
  /** director: các cảnh tự do do Đạo diễn AI dựng (không có cảnh mở đầu/kết riêng) */
  format?: "classic" | "director";
  voice_tuning?: VoiceTuning | null;
  title: string;
  description?: string;
  hashtags?: string[];
  intro: string;
  steps: ScriptStep[];
  outro: string;
  /** Câu thoại có cảm xúc của lời mở đầu / lời kết (như ScriptStep.lines), chỉ dùng khi ghép lại bằng intro / outro */
  intro_lines?: ScriptLine[];
  outro_lines?: ScriptLine[];
};

/** Cài đặt tạo video lưu kèm video: yêu cầu của job trừ những phần chỉ có nghĩa với đúng job đó. */
export type VideoSettings = Omit<JobInput, "topic" | "script" | "sourceVideoId" | "feedback" | "baseJobId">;

export type VideoDetail = VideoItem & {
  /** Prompt (chủ đề/yêu cầu cho AI) đã dùng để tạo video, lưu cùng video nên vẫn còn khi xóa job; null với video cũ không còn job */
  prompt: string | null;
  settings: VideoSettings | null;
  script: Script | null;
  assets: (AssetItem & { step: number; position: number })[];
  contacts: { id: string; name: string; company: string }[];
};

export type JobStatus = "queued" | "running" | "succeeded" | "failed" | "canceled";

export type JobInput = {
  topic: string;
  numSteps?: number | null;
  language?: string;
  voice?: string;
  /** giọng thứ hai đọc xen kẽ các bước chẵn; với kịch bản hai nhân vật là giọng nhân vật 2 (chỉ khi không có voiceCast) */
  voice2?: string | null;
  /** số người nói, chuyển giọng theo cảnh/nhân vật, giọng riêng từng người; null/job cũ = tự động như trước */
  voiceCast?: VoiceCast | null;
  /** giữ giọng đều: không đổi tốc độ/cao độ theo cảm xúc từng câu (job cũ: không) */
  voiceSteady?: boolean;
  /** video câm: mỗi từ của lời bình đổi thành "..." trước khi đưa vào mô hình giọng đọc (job cũ: không) */
  voiceMute?: boolean;
  rate?: string;
  /** cao độ giọng, vd "+6Hz" */
  pitch?: string;
  /** hiệu ứng giọng: dễ thương, sóc chuột, trầm, robot, radio, vang */
  voiceEffect?: VoiceEffect;
  /** AI được tinh chỉnh cao độ/tốc độ quanh mức đã chọn cho hợp video (job cũ: không) */
  aiVoice?: boolean;
  /** loại video: hướng dẫn, top danh sách, mẹo, sự thật, quảng cáo, kể chuyện */
  videoType?: VideoType;
  /** giọng văn mong muốn của kịch bản */
  tone?: string;
  /** phong cách viết: người dẫn, video essay, hai nhân vật, hài meme (job cũ: tự động) */
  writingStyle?: WritingStyle;
  length?: VideoLength;
  /** nhịp dựng, chuyển cảnh, phụ đề, màu, logo, lời kêu gọi... (job cũ không có: dựng như trước) */
  style?: VideoStyle;
  /** cách dựng hình: classic (moviepy + Pillow) hoặc manim (ManimGL, renderer trong engine-manim/); job cũ: classic */
  renderer?: Renderer;
  /** độ phân giải: standard (720p) hoặc full_hd (cạnh ngắn 1080); job cũ: standard */
  resolution?: Resolution;
  /**
   * Đổi giọng video cũ: id job đã làm video đó. Engine mở project của job (engine/videogen/project.py), giữ kịch bản, tùy chọn dựng
   * và đúng những hình/clip đã dùng, chỉ tạo lại giọng đọc theo các trường giọng của yêu cầu này.
   */
  revoiceJobId?: string | null;
  aspect: "16:9" | "9:16" | "1:1";
  layout: "normal" | "split";
  /** id asset video làm nền (bố cục chia đôi) */
  bgVideoId?: string | null;
  imageStyle: "auto" | "cover" | "frame";
  webImages: boolean;
  /** Loại nội dung tìm trên mạng: ảnh, clip video (Creative Commons/stock) hoặc AI chọn cho từng bước */
  webMedia?: "image" | "video" | "auto";
  /** số clip video ghép nối tiếp trong một bước (1-6) */
  clipsPerStep?: number;
  /** tần suất đổi hình: cứ chừng này giây đổi sang ảnh/clip mới; null = tự động (job cũ: tự động) */
  visualInterval?: number | null;
  /** số ảnh meme / clip meme trong video (Đạo diễn AI): null = AI quyết định, 0 = không dùng, N = đúng N */
  memeImages?: number | null;
  memeVideos?: number | null;
  /** công cụ tìm ảnh ưu tiên (Brave, Google...); nguồn khác làm dự phòng. Job cũ: auto */
  searchEngine?: SearchEngine;
  libraryMode: "off" | "auto" | "selected";
  /** AI chỉ xem asset có ít nhất một trong các tag này (chế độ "auto"); trống = cả thư viện */
  libraryTags?: string[];
  /** tên cũ của libraryTags (job tạo khi mới chọn được một tag) */
  libraryTag?: string | null;
  /** AI chỉ xem asset trong các thư mục này (tính cả thư mục con, chế độ "auto"); trống = cả thư viện */
  libraryFolders?: string[];
  /** asset chọn làm nội dung chính (chế độ "selected"), theo thứ tự */
  assetIds?: string[];
  /** tên cũ của assetIds (job tạo trước khi đổi sang asset) */
  imageIds?: string[];
  /** id asset audio làm nhạc nền */
  musicId?: string | null;
  /** Đạo diễn AI được gắn âm thanh ngắn trong Assets (tiếng động, meme sound) vào câu thoại, ngoài nhạc nền; job cũ: không */
  soundEffects?: boolean;
  /** âm lượng nhạc nền 0-1 */
  musicVolume?: number;
  contactId?: string | null;
  script?: Script | null;
  /** id video gốc khi render lại từ kịch bản đã sửa */
  sourceVideoId?: string | null;
  /** Đạo diễn AI: AI tự lên kịch bản qua nhiều lượt (tìm asset/meme/clip, dựng cảnh, tự duyệt), giọng đổi cảm xúc từng câu */
  director?: boolean;
  /** góp ý của người dùng để Đạo diễn AI sửa lại video của job baseJobId */
  feedback?: string | null;
  baseJobId?: string | null;
};

/** Một bước suy nghĩ/hành động của Đạo diễn AI (engine ghi vào director.jsonl). */
export type AgentEvent = {
  t: number;
  turn: number;
  kind: "thought" | "action" | "result" | "warn" | "done";
  text: string;
};

export type JobItem = {
  id: string;
  status: JobStatus;
  topic: string;
  input: JobInput;
  progress: number;
  stage: string | null;
  message: string | null;
  error: string | null;
  videoId: string | null;
  contactId: string | null;
  createdAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  /** Thời gian job đã chạy thực tế (giây), ghi lại khi job kết thúc */
  durationSeconds: number | null;
  /** Ước tính thời gian chạy (giây), tính từ lịch sử job tương tự lúc tạo job */
  estimatedSeconds: number | null;
};

export type JobDetail = JobItem & { log: string; video: VideoItem | null; agent: AgentEvent[] };

export const CONTACT_STATUSES = {
  lead: "Tiềm năng",
  contacted: "Đã liên hệ",
  negotiating: "Đang trao đổi",
  customer: "Khách hàng",
  lost: "Ngừng",
} as const;
export type ContactStatus = keyof typeof CONTACT_STATUSES;

export const ACTIVITY_TYPES = {
  note: "Ghi chú",
  call: "Gọi điện",
  email: "Email",
  meeting: "Gặp mặt",
} as const;
export type ActivityType = keyof typeof ACTIVITY_TYPES;

export type Contact = {
  id: string;
  name: string;
  company: string;
  phone: string;
  email: string;
  status: ContactStatus;
  source: string;
  notes: string;
  tags: string[];
  followUpAt: string | null;
  videoCount: number;
  lastActivityAt: string | null;
  createdAt: string;
  updatedAt: string;
};

export type Activity = {
  id: string;
  type: ActivityType;
  content: string;
  createdAt: string;
};

export type ContactDetail = Contact & { activities: Activity[]; videos: VideoItem[] };

export type TagCount = { name: string; assets: number; videos: number; contacts: number };

export type Page<T> = { items: T[]; total: number };

export type EngineHealth = {
  ok: boolean;
  problems: string[];
  warnings?: string[];
  ocr?: string | null;
  vision?: string | null;
  /** model viết kịch bản / Đạo diễn AI engine sẽ dùng */
  model?: string;
  director_model?: string;
  python?: string;
  deepseek?: boolean;
  image_providers?: string[];
  /** mọi công cụ tìm ảnh và đã có key chưa */
  search_engines?: Partial<Record<SearchEngine, boolean>>;
  video_providers?: string[];
  voice?: string;
  /** phiên bản manimgl đã cài (engine ManimGL), null = chưa cài */
  manimgl?: string | null;
  /** có LaTeX cho công thức Tex trong cảnh Đạo diễn AI vẽ bằng code ManimGL */
  manim_tex?: boolean;
  /** có FPT_AI_API_KEY (giọng FPT.AI) */
  fpt_tts?: boolean;
  /** đã cài thư viện zerotts (giọng ZeroTTS chạy trên máy) */
  zerotts?: boolean;
  font?: string | null;
  moviepy?: string;
};

export type TokenCheckStatus = "ok" | "invalid" | "error";

/** Token/API key của một dịch vụ. Giá trị thật không bao giờ gửi về giao diện, chỉ có bản che bớt. */
export type TokenItem = {
  id: string;
  provider: TokenProvider;
  name: string;
  /** giá trị che bớt, vd "sk-a••••9f3c" */
  masked: string;
  /** token đang dùng của dịch vụ: được truyền cho engine khi chạy job (mỗi dịch vụ tối đa một) */
  active: boolean;
  note: string;
  /** thiết lập đi kèm token theo khóa trong TOKEN_PROVIDERS[...].options (vd model, base_url); khóa chưa đặt thì không có */
  options: Record<string, string>;
  /** kết quả lần kiểm tra gần nhất: ok = dùng được, invalid = sai/hết hạn/không có quyền, error = không kiểm tra được (mạng...) */
  lastStatus: TokenCheckStatus | null;
  lastMessage: string | null;
  lastCheckedAt: string | null;
  createdAt: string;
  updatedAt: string;
};

export type Stats = {
  videos: number;
  assets: number;
  assetsAnalyzing: number;
  contacts: number;
  jobsActive: number;
  followUpsDue: number;
};
