// Shared by Next build rewrites and server calls. Do not mirror an internal
// origin into NEXT_PUBLIC_* or forward any credentials encoded in a URL.
/** @param {Record<string, string | undefined>} [source] */
function backendOrigin(source = process.env) {
  const base = source.NEXT_PUBLIC_API_BASE_URL?.trim() || source.MARKETER_API_BASE_URL?.trim();
  if (!base) return "";
  const u = new URL(base);
  const local = ["127.0.0.1", "localhost", "[::1]"].includes(u.hostname);
  if ((u.protocol !== "https:" && !(local && u.protocol === "http:")) ||
      u.username || u.password || u.search || u.hash || u.pathname !== "/") {
    throw new Error("Configure a plain HTTPS Marketer API origin. Local development can use loopback.");
  }
  return u.origin;
}

module.exports = { backendOrigin };
