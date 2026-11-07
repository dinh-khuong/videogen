// Vỏ desktop của VideoGen Studio: chạy server web (web/ build dạng standalone) bằng Node đi kèm trên cổng cục bộ rồi mở nó trong cửa sổ Electron.
// Web app không biết gì về Electron: mọi thứ (database, hàng đợi job, engine Python) vẫn chạy trong tiến trình server như khi `npm run dev`.
import { app, BrowserWindow, dialog, nativeTheme, screen, session, shell } from "electron";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { activeWork, pickPort, startBackend, stopBackend, waitReady } from "./backend.js";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
// Bản đóng gói: web, engine và Node nằm trong resources/ (extraResources). Chạy `npm start`: web + Node lấy từ .stage/ (do `npm run stage` tạo),
// engine lấy thẳng từ thư mục engine/ của repo để sửa Python không cần build lại.
const bundleDir = app.isPackaged ? process.resourcesPath : path.join(desktopDir, ".stage");
const engineDir = app.isPackaged ? path.join(bundleDir, "engine") : path.resolve(desktopDir, "..", "engine");
const nodeBin = process.env.VIDEOGEN_NODE || path.join(bundleDir, "node", process.platform === "win32" ? "node.exe" : "node");
const appDir = path.join(bundleDir, "app");

const PREFERRED_PORT = Number(process.env.VIDEOGEN_PORT) || 34010;
// VIDEOGEN_URL: mở một server đang chạy sẵn (vd http://localhost:3400 của `npm run dev`) thay vì tự chạy server.
const remoteUrl = process.env.VIDEOGEN_URL || "";

let win = null;
let backend = null;
let serverUrl = remoteUrl;
let quitting = false;
let asking = false;

const stateFile = () => path.join(app.getPath("userData"), "window-state.json");

function loadWindowState() {
  try {
    const s = JSON.parse(fs.readFileSync(stateFile(), "utf8"));
    // Bỏ vị trí cũ nếu màn hình đó không còn (rút màn hình ngoài) để cửa sổ không nằm ngoài tầm nhìn.
    const visible = screen.getAllDisplays().some(({ workArea: a }) => s.x >= a.x - 20 && s.y >= a.y - 20 && s.x < a.x + a.width - 100 && s.y < a.y + a.height - 100);
    return visible ? s : { width: s.width, height: s.height, maximized: s.maximized };
  } catch {
    return {};
  }
}

function saveWindowState() {
  if (!win || win.isDestroyed()) return;
  try {
    fs.writeFileSync(stateFile(), JSON.stringify({ ...win.getNormalBounds(), maximized: win.isMaximized() }));
  } catch {
    // không lưu được thì lần sau mở cỡ mặc định
  }
}

const escapeHtml = (s) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

function pageUrl(body) {
  const html = `<!doctype html><meta charset="utf-8"><title>VideoGen Studio</title>
<style>
  :root { color-scheme: light dark; font-family: system-ui, sans-serif; }
  body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #f6f6f4; color: #18181b; }
  @media (prefers-color-scheme: dark) { body { background: #0e0e11; color: #e4e4e7; } }
  main { max-width: 640px; padding: 24px; text-align: center; }
  .logo { width: 56px; height: 56px; border-radius: 14px; background: #e95420; margin: 0 auto 20px; display: grid; place-items: center; }
  .logo svg { width: 26px; fill: #fff; }
  h1 { font-size: 18px; margin: 0 0 8px; }
  p { margin: 0 0 12px; opacity: .75; }
  pre { text-align: left; white-space: pre-wrap; word-break: break-word; max-height: 40vh; overflow: auto; padding: 12px; border-radius: 8px; background: rgb(127 127 127 / .15); font-size: 12px; }
</style>
<main><div class="logo"><svg viewBox="0 0 24 24"><path d="M8 5.5v13l10.5-6.5L8 5.5Z"/></svg></div>${body}</main>`;
  return "data:text/html;charset=utf-8," + encodeURIComponent(html);
}

const showStarting = () => win.loadURL(pageUrl("<h1>Đang khởi động…</h1><p>Server web đang chạy lên, vài giây nữa là xong.</p>"));

function showError(title, detail) {
  if (!win || win.isDestroyed()) return;
  win.loadURL(pageUrl(`<h1>${escapeHtml(title)}</h1><p>Đóng cửa sổ này rồi mở lại app để thử lại.</p><pre>${escapeHtml(detail)}</pre>`));
}

function openExternal(target) {
  try {
    const { protocol } = new URL(target);
    if (["http:", "https:", "mailto:"].includes(protocol)) shell.openExternal(target);
  } catch {
    // địa chỉ không hợp lệ thì bỏ qua
  }
}

function createWindow() {
  const state = loadWindowState();
  const w = new BrowserWindow({
    width: state.width || 1360,
    height: state.height || 860,
    x: state.x,
    y: state.y,
    minWidth: 960,
    minHeight: 600,
    backgroundColor: nativeTheme.shouldUseDarkColors ? "#0e0e11" : "#f6f6f4",
    autoHideMenuBar: true,
    webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, spellcheck: false },
  });
  if (state.maximized) w.maximize();

  // Chỉ trang của chính server này nằm trong cửa sổ; link ra ngoài mở bằng trình duyệt mặc định.
  const isInternal = (target) => {
    try {
      return new URL(target).origin === new URL(serverUrl).origin;
    } catch {
      return false;
    }
  };
  w.webContents.setWindowOpenHandler(({ url }) => {
    if (isInternal(url)) return { action: "allow" };
    openExternal(url);
    return { action: "deny" };
  });
  w.webContents.on("will-navigate", (event, url) => {
    if (isInternal(url)) return;
    event.preventDefault();
    openExternal(url);
  });

  w.on("close", (event) => {
    saveWindowState();
    if (quitting) return;
    event.preventDefault();
    requestQuit();
  });
  w.on("closed", () => (win = null));
  return w;
}

async function launch() {
  if (remoteUrl) return remoteUrl;
  for (const [what, file] of [["Node", nodeBin], ["bản build web", path.join(appDir, "server.js")]]) {
    if (!fs.existsSync(file)) throw new Error(`Không thấy ${what} (${file}).\nChạy \`npm run stage\` trong desktop/ để build trước.`);
  }
  const port = await pickPort(PREFERRED_PORT);
  backend = startBackend({
    nodeBin,
    appDir,
    port,
    env: {
      // Dữ liệu của app nằm trong thư mục dữ liệu người dùng, tách khỏi data/ của repo (đặt DATA_DIR để dùng chỗ khác).
      DATA_DIR: process.env.DATA_DIR || path.join(app.getPath("userData"), "data"),
      ENGINE_DIR: process.env.ENGINE_DIR || engineDir,
      // App mở từ launcher macOS có PATH rất ngắn, không thấy ffmpeg/python cài bằng Homebrew.
      ...(process.platform === "darwin" && { PATH: [process.env.PATH, "/opt/homebrew/bin", "/usr/local/bin"].filter(Boolean).join(":") }),
    },
  });
  serverUrl = backend.url;
  try {
    await waitReady(backend);
  } catch (e) {
    throw new Error(`${e.message}\n\n${backend.log()}`);
  }
  backend.exited.then(({ code, signal }) => {
    if (!quitting) showError("Server web đã dừng", `Mã thoát: ${code ?? signal}\n\n${backend.log()}`);
  });
  return serverUrl;
}

async function confirmQuit() {
  const work = await activeWork(serverUrl);
  if (!work || (!work.jobs && !work.assets)) return true;
  const lines = [];
  if (work.jobs) lines.push(`${work.jobs} video đang dựng hoặc chờ trong hàng đợi`);
  if (work.assets) lines.push(`${work.assets} asset đang được phân tích`);
  const { response } = await dialog.showMessageBox(win && !win.isDestroyed() ? win : undefined, {
    type: "warning",
    buttons: ["Thoát", "Ở lại"],
    defaultId: 1,
    cancelId: 1,
    title: "Thoát VideoGen Studio?",
    message: lines.join("; ") + ".",
    detail: "Thoát sẽ dừng các việc đang chạy. Video dở dang được đánh dấu lỗi để bạn chạy lại sau.",
  });
  return response === 0;
}

/** Hỏi lại khi còn việc đang chạy, tắt server (dừng cả engine Python/ffmpeg) rồi thoát. Gọi từ nút đóng cửa sổ và từ lệnh thoát của app. */
async function requestQuit() {
  if (quitting || asking) return;
  asking = true;
  try {
    // Server do app tự chạy mới hỏi và tắt; VIDEOGEN_URL là server của người dùng nên để yên.
    if (backend && !(await confirmQuit())) return;
    quitting = true;
    if (backend) await stopBackend(backend);
    app.quit();
  } finally {
    asking = false;
  }
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (!win) return;
    if (win.isMinimized()) win.restore();
    win.focus();
  });
  app.on("before-quit", (event) => {
    if (quitting) return;
    event.preventDefault();
    requestQuit();
  });
  app.on("window-all-closed", () => app.quit());

  app.whenReady().then(async () => {
    // Trang chỉ cần toàn màn hình (xem video) và sao chép; không cấp camera, mic, vị trí...
    session.defaultSession.setPermissionRequestHandler((_contents, permission, callback) =>
      callback(permission === "fullscreen" || permission === "clipboard-sanitized-write"),
    );
    win = createWindow();
    await showStarting();
    try {
      const url = await launch();
      if (win) await win.loadURL(url);
    } catch (e) {
      showError("Không khởi động được VideoGen Studio", e.message);
    }
  });
}
