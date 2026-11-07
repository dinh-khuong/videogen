// Chạy server web (Next standalone) như tiến trình con của app desktop và chờ tới khi nhận được request.
import { spawn } from "node:child_process";
import net from "node:net";

export const HOST = "127.0.0.1";

function listen(port) {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once("error", reject);
    probe.listen(port, HOST, () => {
      const { port: got } = probe.address();
      probe.close(() => resolve(got));
    });
  });
}

/** Cổng cố định để origin không đổi giữa các lần mở (localStorage giữ cài đặt form và giao diện sáng/tối); bận thì lấy cổng trống bất kỳ. */
export async function pickPort(preferred) {
  try {
    return await listen(preferred);
  } catch {
    return await listen(0);
  }
}

/** Spawn `node server.js` trong appDir. `log()` trả về phần cuối stdout/stderr để báo lỗi khi server không lên. */
export function startBackend({ nodeBin, appDir, port, env }) {
  const child = spawn(nodeBin, ["server.js"], {
    cwd: appDir,
    env: { ...process.env, ...env, NODE_ENV: "production", PORT: String(port), HOSTNAME: HOST, NEXT_TELEMETRY_DISABLED: "1" },
    stdio: ["ignore", "pipe", "pipe"],
    windowsHide: true,
  });
  let tail = "";
  const keep = (chunk) => {
    process.stdout.write(chunk);
    tail = (tail + chunk).slice(-8000);
  };
  child.stdout.setEncoding("utf8").on("data", keep);
  child.stderr.setEncoding("utf8").on("data", keep);
  const exited = new Promise((resolve) => {
    child.once("error", (e) => {
      tail += `\n${e.message}`;
      resolve({ code: null, signal: null });
    });
    child.once("exit", (code, signal) => resolve({ code, signal }));
  });
  return { child, exited, url: `http://${HOST}:${port}`, log: () => tail.trim() };
}

/** Chờ server trả lời; ném lỗi nếu nó thoát trước hoặc quá thời hạn. */
export async function waitReady(backend, timeoutMs = 60_000) {
  let dead = false;
  backend.exited.then(() => (dead = true));
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (dead) throw new Error("Server web thoát trước khi sẵn sàng.");
    try {
      await fetch(backend.url, { signal: AbortSignal.timeout(2000) });
      return;
    } catch {
      await new Promise((r) => setTimeout(r, 250));
    }
  }
  throw new Error("Server web không lên sau " + Math.round(timeoutMs / 1000) + " giây.");
}

/**
 * Tắt server. Trên Unix gửi SIGTERM để Next chạy handler thoát, nhờ đó runner/analyzer dừng engine Python (và ffmpeg) đang chạy;
 * quá 5 giây thì SIGKILL. Windows không có SIGTERM, dùng taskkill cho cả cây tiến trình (engine không detach trên Windows).
 */
export async function stopBackend(backend) {
  const { child, exited } = backend;
  if (child.exitCode !== null || child.signalCode !== null) return;
  if (process.platform === "win32") {
    spawn("taskkill", ["/pid", String(child.pid), "/T", "/F"], { windowsHide: true, stdio: "ignore" });
  } else {
    child.kill("SIGTERM");
  }
  const force = setTimeout(() => child.kill("SIGKILL"), 5000);
  await exited;
  clearTimeout(force);
}

/** Số video đang dựng/chờ và asset đang phân tích (null khi server không trả lời), để hỏi lại trước khi thoát. */
export async function activeWork(url) {
  try {
    const res = await fetch(`${url}/api/stats`, { signal: AbortSignal.timeout(1500) });
    const stats = await res.json();
    return { jobs: stats.jobsActive ?? 0, assets: stats.assetsAnalyzing ?? 0 };
  } catch {
    return null;
  }
}
