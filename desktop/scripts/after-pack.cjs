// electron-builder bỏ mọi thư mục node_modules khỏi extraResources (kể cả khi đặt filter), mà server standalone cần
// app/node_modules và app/.next/node_modules (bản trỏ tới better-sqlite3...). Nên app/ được chép thẳng vào resources/ ở bước này.
const fs = require("node:fs");
const path = require("node:path");

exports.default = async function afterPack(context) {
  const resourcesDir = context.packager.getResourcesDir(context.appOutDir);
  const dest = path.join(resourcesDir, "app");
  fs.rmSync(dest, { recursive: true, force: true });
  fs.cpSync(path.join(__dirname, "..", ".stage", "app"), dest, { recursive: true, dereference: true });
};
