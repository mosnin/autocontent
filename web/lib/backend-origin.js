// Shared by Next build rewrites and server calls. Do not mirror an internal
// origin into NEXT_PUBLIC_* or forward any credentials encoded in a URL.
/** @param {Record<string, string | undefined>} [source] */
function backendOrigin(source = process.env) {
  const base = source.NEXT_PUBLIC_API_BASE_URL?.trim() || source.MARKETER_API_BASE_URL?.trim();
  if (!base) return "";
  let u;
  try { u = new URL(base); }
  catch { throw new Error("Configure a valid Marketer API origin."); }
  const local = ["127.0.0.1", "localhost", "[::1]"].includes(u.hostname);
  if ((u.protocol !== "https:" && !(local && u.protocol === "http:")) ||
      u.username || u.password || u.search || u.hash || u.pathname !== "/") {
    throw new Error("Configure a plain HTTPS Marketer API origin. Local development can use loopback.");
  }
  return u.origin;
}

/** @param {Record<string, string | undefined>} [source] */
function verifyDeploymentIdentity(source = process.env) {
  const mode = source.ADMETOS_REQUIRED?.trim().toLowerCase();
  if (mode === undefined || ["0", "false", "off", "no", "f", "n"].includes(mode)) return;
  if (!["1", "true", "on", "yes", "t", "y"].includes(mode)) {
    throw new Error("ADMETOS_REQUIRED must be true or false.");
  }
  if (![source.ADMETOS_CLIENT_ID, source.ADMETOS_CLIENT_SECRET,
        source.ADMETOS_ISSUER].every(v => v?.trim())) {
    throw new Error("This deployment requires the three Admetos identity settings.");
  }
  let issuer;
  try { issuer = new URL(source.ADMETOS_ISSUER?.trim() ?? ""); }
  catch { throw new Error("Admetos sign-in requires a valid issuer."); }
  if (issuer.protocol !== "https:" || issuer.username || issuer.password ||
      issuer.search || issuer.hash || !backendOrigin(source).startsWith("https://")) {
    throw new Error("Admetos sign-in requires trusted HTTPS issuer and API settings.");
  }
  if (source.NEXT_PUBLIC_SITE_URL !== undefined &&
      !backendOrigin({ MARKETER_API_BASE_URL: source.NEXT_PUBLIC_SITE_URL }).startsWith("https://")) {
    throw new Error("Use the registered HTTPS callback origin for Marketer.");
  }
  if (source.NEXT_PUBLIC_API_BASE_URL?.trim() && source.MARKETER_API_BASE_URL?.trim() &&
      backendOrigin({ MARKETER_API_BASE_URL: source.MARKETER_API_BASE_URL }) !== backendOrigin(source)) {
    throw new Error("The two Marketer API origins must agree in managed deployments.");
  }
}

module.exports = { backendOrigin, verifyDeploymentIdentity };
