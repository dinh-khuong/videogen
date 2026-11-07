// Gom mọi thứ app desktop cần vào desktop/.stage/ (electron-builder đóng gói thư mục này vào resources/):
//   app/            web/ build dạng standalone (server.js + node_modules đã lọc + .next/static + drizzle/)
//   engine/         engine Python (mã nguồn, không kèm .venv/output/.env)
//   engine-manim/   renderer ManimGL, nằm cạnh engine/ như trong repo
//   node/           bản Node đang chạy script này, để server web không phụ thuộc Node trên máy người dùng
// Web được build trong một bản sao (.stage/web-build) nên không đụng web/.next của `npm run dev`.
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repoDir = path.resolve(desktopDir, "..");
const webDir = path.join(repoDir, "web");
const stageDir = path.join(desktopDir, ".stage");
const buildDir = path.join(stageDir, "web-build");

// better-sqlite3 build cho đúng major của Node trong .nvmrc và Node đi kèm app chính là bản đang chạy script này,
// nên phải khớp, nếu không server sẽ segfault khi mở DB (xem web/scripts/check-node.mjs).
const wanted = fs.readFileSync(path.join(webDir, ".nvmrc"), "utf8").trim().replace(/^v/, "").split(".")[0];
if (process.versions.node.split(".")[0] !== wanted) {
  console.error(`\nĐang chạy Node ${process.versions.node}, nhưng bản desktop cần Node ${wanted} (web/.nvmrc). Chạy \`nvm use ${wanted}\` rồi thử lại.\n`);
  process.exit(1);
}

const env = { ...process.env, PATH: path.dirname(process.execPath) + path.delimiter + process.env.PATH };

function run(cmd, args, options) {
  const res = spawnSync(cmd, args, { stdio: "inherit", env, shell: process.platform === "win32" && cmd === "npm", ...options });
  if (res.status !== 0) {
    console.error(`\nLệnh thất bại: ${cmd} ${args.join(" ")}`);
    process.exit(res.status ?? 1);
  }
}

function copy(src, dest, filter) {
  fs.rmSync(dest, { recursive: true, force: true });
  fs.cpSync(src, dest, { recursive: true, dereference: true, filter });
}

// 1. Bản sao web/ để build. Không chép node_modules, .next, data, .env* (không để khóa API lọt vào bản build); giữ node_modules/.next của bản sao cho lần sau nhanh.
console.log("==> Chép web/ vào .stage/web-build");
fs.mkdirSync(buildDir, { recursive: true });
const skipWeb = (name) => ["node_modules", ".next", "data"].includes(name) || (name.startsWith(".env") && name !== ".env.example") || name.endsWith(".tsbuildinfo");
for (const entry of fs.readdirSync(webDir)) {
  if (!skipWeb(entry)) copy(path.join(webDir, entry), path.join(buildDir, entry));
}

// 2. Cài dependency đúng theo lockfile (chỉ khi lockfile đổi), rồi build standalone.
const lockStamp = path.join(buildDir, "node_modules", ".stage-lock");
const lock = fs.readFileSync(path.join(webDir, "package-lock.json"), "utf8");
if (!fs.existsSync(lockStamp) || fs.readFileSync(lockStamp, "utf8") !== lock) {
  console.log("==> npm ci");
  run("npm", ["ci"], { cwd: buildDir });
  fs.writeFileSync(lockStamp, lock);
}
console.log("==> next build (standalone)");
run(process.execPath, [path.join(buildDir, "node_modules", "next", "dist", "bin", "next"), "build"], {
  cwd: buildDir,
  env: { ...env, NEXT_OUTPUT: "standalone", NEXT_TELEMETRY_DISABLED: "1" },
});

// 3. Ghép app/: standalone không kèm .next/static, public và drizzle/ (migration đọc từ process.cwd() lúc chạy).
console.log("==> Ghép .stage/app");
const standalone = path.join(buildDir, ".next", "standalone");
if (!fs.existsSync(path.join(standalone, "server.js"))) {
  console.error(`Không thấy server.js trong ${standalone}: bố cục output standalone khác dự kiến.`);
  process.exit(1);
}
const appDir = path.join(stageDir, "app");
copy(standalone, appDir);
copy(path.join(buildDir, ".next", "static"), path.join(appDir, ".next", "static"));
copy(path.join(buildDir, "drizzle"), path.join(appDir, "drizzle"));
if (fs.existsSync(path.join(buildDir, "public"))) copy(path.join(buildDir, "public"), path.join(appDir, "public"));

// 4. Engine Python (+ ManimGL). Không kèm môi trường ảo, kết quả dựng và .env (khóa API đã lưu trong trang Token API của app).
console.log("==> Chép engine/ và engine-manim/");
const skipPython = new Set([".venv", "venv", "__pycache__", "output", ".env", ".ruff_cache", ".pytest_cache"]);
const pythonFilter = (src) => !skipPython.has(path.basename(src)) && !src.endsWith(".pyc");
for (const dir of ["engine", "engine-manim"]) copy(path.join(repoDir, dir), path.join(stageDir, dir), pythonFilter);

// 5. Node đi kèm.
console.log("==> Chép Node " + process.versions.node);
const nodeDest = path.join(stageDir, "node", path.basename(process.execPath));
fs.rmSync(path.dirname(nodeDest), { recursive: true, force: true });
fs.mkdirSync(path.dirname(nodeDest), { recursive: true });
fs.copyFileSync(process.execPath, nodeDest);
fs.chmodSync(nodeDest, 0o755);

console.log(`\nXong: ${stageDir}\nChạy thử: npm start   |   đóng gói: npm run pack (thư mục) hoặc npm run dist (bộ cài)`);
