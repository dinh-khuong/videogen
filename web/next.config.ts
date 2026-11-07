import type { NextConfig } from "next";

// Bản desktop (desktop/) đóng gói server thành thư mục tự đủ; chỉ bật khi build cho nó, `npm run build` thường không đổi.
const standalone = process.env.NEXT_OUTPUT === "standalone";

const nextConfig: NextConfig = {
  /* config options here */
  cacheComponents: true,
  partialPrefetching: true,
  output: standalone ? "standalone" : undefined,
  // Ghim gốc truy vết về thư mục web: không thì Next lấy thư mục cha gần nhất có package-lock.json làm gốc và lồng server.js vào thư mục con.
  outputFileTracingRoot: standalone ? process.cwd() : undefined,
  // Trang "Ảnh" cũ nay là "Assets" (ảnh + video)
  redirects() {
    return [{ source: "/images", destination: "/assets", permanent: false }];
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
