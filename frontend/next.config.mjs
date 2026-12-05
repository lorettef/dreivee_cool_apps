export default {
  output: "standalone",
  trailingSlash: Boolean(process.env.DEV_API_ORIGIN),
  async headers() {
    return [{
      source: "/voice/:name([a-f0-9]{24}).mp3",
      headers: [{ key: "Cache-Control", value: "public, max-age=31536000, immutable" }],
    }, {
      source: "/scenarios/:video(21school-faststart-v1|kvartal-truda-faststart-v1).mp4",
      headers: [{ key: "Cache-Control", value: "public, max-age=31536000, immutable" }],
    }, {
      source: "/shortcuts/drivee.shortcut",
      headers: [
        { key: "Content-Type", value: "application/octet-stream" },
        { key: "Content-Disposition", value: "attachment; filename=Drivee.shortcut; filename*=UTF-8''" + encodeURIComponent("Драйви.shortcut") },
      ],
    }];
  },
  async rewrites() {
    const origin = process.env.DEV_API_ORIGIN;
    return origin ? [{ source: "/api/:path*/", destination: `${origin}/api/:path*/` }] : [];
  },
};
