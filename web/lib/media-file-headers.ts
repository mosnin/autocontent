// Headers for an uploaded media slot served from this origin. The bytes are
// an admin's upload, so they are never trusted to be inert: the type comes
// from the stored extension, the response cannot run script or load anything
// if opened directly (a sandboxed, empty CSP), and an SVG, which can carry
// script, is an attachment. An <img> still draws it; a navigation downloads it.

const TYPES: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  webp: "image/webp",
  gif: "image/gif",
  svg: "image/svg+xml",
};

export const MEDIA_FILE_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox";

export function mediaFileHeaders(id: string, ext: string): Record<string, string> | null {
  const type = TYPES[ext];
  if (!type) return null;
  const headers: Record<string, string> = {
    "content-type": type,
    "cache-control": "public, max-age=60",
    "content-security-policy": MEDIA_FILE_CSP,
    "x-content-type-options": "nosniff",
  };
  if (ext === "svg") headers["content-disposition"] = `attachment; filename="${id}.svg"`;
  return headers;
}
