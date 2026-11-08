"use client";

import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";
import { api, useApi } from "@/lib/client";
import type { JobDetail, JobInput, JobItem, VideoDetail } from "@/lib/types";
import { DEFAULT_VOICE, languageOf, type VoiceSettings } from "@/lib/video-options";
import { Button, Card, ErrorBox, Loading } from "./ui";
import { VoiceFields } from "./video-style-fields";

/**
 * Đổi giọng một video đã làm: engine mở lại project của job đã tạo video (kịch bản, tùy chọn dựng, đúng những hình/clip đã dùng)
 * và chỉ tạo lại giọng đọc rồi dựng video mới. Video gốc không đổi; không gọi AI viết kịch bản, không tìm lại ảnh.
 */
export function RevoiceCard({ video }: { video: VideoDetail }) {
  const [open, setOpen] = useState(false);
  return (
    <Card className="space-y-3 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="font-semibold text-zinc-900">Đổi giọng</h2>
          <p className="text-sm text-zinc-500">
            Giữ nguyên kịch bản, hình và cách dựng, chỉ đọc lại bằng giọng khác; ra một video mới, video này không đổi.
          </p>
        </div>
        {!open && <Button onClick={() => setOpen(true)}>Đổi giọng</Button>}
      </div>
      {open && <RevoicePanel video={video} onCancel={() => setOpen(false)} />}
    </Card>
  );
}

function RevoicePanel({ video, onCancel }: { video: VideoDetail; onCancel: () => void }) {
  const job = useApi<JobDetail>(video.jobId ? `/api/jobs/${video.jobId}` : null);
  if (video.jobId && !job.data && !job.error) return <Loading />;
  return <RevoiceForm video={video} source={job.data?.input ?? null} onCancel={onCancel} />;
}

function RevoiceForm({ video, source, onCancel }: { video: VideoDetail; source: JobInput | null; onCancel: () => void }) {
  const router = useRouter();
  // Bắt đầu từ giọng của job gốc; phần AI đã tinh chỉnh được gộp vào tốc độ/cao độ (engine bỏ tinh chỉnh cũ, không cộng lần nữa)
  const tuning = video.script?.voice_tuning ?? null;
  const [voice, setVoice] = useState<VoiceSettings>(() => {
    const lang = languageOf(source?.language);
    const base: VoiceSettings = source
      ? {
          language: lang.value,
          voice: source.voice || lang.voices[0].value,
          voice2: source.voice2 || "",
          rate: source.rate || "+0%",
          pitch: source.pitch || "+0Hz",
          effect: source.voiceEffect ?? "none",
          aiTune: false,
          cast: source.voiceCast ?? null,
          steady: source.voiceSteady === true,
          mute: source.voiceMute === true,
        }
      : { ...DEFAULT_VOICE, aiTune: false };
    return tuning ? { ...base, rate: tuning.final_rate || base.rate, pitch: tuning.final_pitch || base.pitch } : base;
  });
  const [busy, setBusy] = useState(false);
  const [navigating, startNavigation] = useTransition();
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const job = await api<JobItem>("/api/jobs", {
        method: "POST",
        json: {
          topic: video.title || "Đổi giọng",
          revoiceJobId: video.jobId,
          sourceVideoId: video.id,
          contactId: video.contacts[0]?.id ?? null,
          language: voice.language,
          voice: voice.voice,
          voice2: voice.cast ? null : voice.voice2 || null,
          voiceCast: voice.cast,
          voiceSteady: voice.steady,
          voiceMute: voice.mute,
          rate: voice.rate,
          pitch: voice.pitch,
          voiceEffect: voice.effect,
        } satisfies Partial<JobInput>,
      });
      startNavigation(() => {
        setBusy(false);
        router.push(`/jobs/${job.id}`);
      });
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  if (!video.jobId) return <ErrorBox message="Video này không còn job gốc nên chưa đổi giọng được." />;
  return (
    <div className="space-y-4">
      <VoiceFields value={voice} onChange={setVoice} lockLanguage />
      <p className="text-xs text-zinc-500">
        Dựng lại toàn bộ video với giọng mới (các cảnh vẽ bằng code được dựng lại cho khớp lời nên có thể mất vài phút). Hình, kịch bản và
        nhạc nền giữ nguyên.
      </p>
      <ErrorBox message={error} />
      <div className="flex gap-2">
        <Button onClick={() => void submit()} disabled={busy || navigating}>
          {busy || navigating ? "Đang tạo..." : "Tạo video với giọng mới"}
        </Button>
        <Button variant="ghost" onClick={onCancel} disabled={busy || navigating}>
          Hủy
        </Button>
      </div>
    </div>
  );
}
