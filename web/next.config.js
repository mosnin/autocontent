/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  env: {
    NEXT_PUBLIC_API_BASE_URL: process.env.NEXT_PUBLIC_API_BASE_URL,
  },
  images: {
    remotePatterns: [
      { protocol: "https", hostname: "images.unsplash.com" },
      { protocol: "https", hostname: "images.pexels.com" },
    ],
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          {
            key: "Permissions-Policy",
            value: "camera=(), microphone=(), geolocation=()",
          },
          // Two years of HTTPS only. No preload: that is a one-way door a
          // deploy should take on purpose.
          { key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" },
          // A policy that cannot break a script or a style (Clerk, GSAP and
          // Next's inline bootstrap all keep working) but shuts the doors
          // that matter: no plugins, no <base> hijack, no framing, no mixed
          // content.
          {
            key: "Content-Security-Policy",
            value: "base-uri 'self'; object-src 'none'; frame-ancestors 'none'; upgrade-insecure-requests",
          },
          // Popups (OAuth providers) keep working; nothing else shares a
          // browsing context group with the app.
          { key: "Cross-Origin-Opener-Policy", value: "same-origin-allow-popups" },
        ],
      },
      // An uploaded media file (app/api/media/file/[id]) is an admin's bytes,
      // never trusted to be inert: opened directly it can run no script and
      // load nothing. Later entries win for the same key, and a header set
      // here replaces one the route sets, so the policy lives here.
      {
        source: "/api/media/file/:id",
        headers: [
          {
            key: "Content-Security-Policy",
            value: "default-src 'none'; style-src 'unsafe-inline'; sandbox",
          },
        ],
      },
    ];
  },
  // The OAuth 2.1 authorization server lives in the FastAPI app, which is
  // where the user table and the grant storage are. These rewrites keep its
  // public identity on marketer.sh, which matters for two reasons: the
  // issuer in the discovery documents has to be an origin a browser really
  // reaches, and the consent screen can only see Clerk's `__session` cookie
  // when the request is same-origin. Nothing is reimplemented here - the
  // request is forwarded verbatim, headers and all.
  async rewrites() {
    const api = process.env.MARKETER_NATIVE_CONNECTOR_URL || process.env.NEXT_PUBLIC_API_BASE_URL;
    if (!api) return [];
    return [
      ...(process.env.MARKETER_NATIVE_CONNECTOR_URL ? [{
        source: "/api/mcp",
        destination: `${api}/api/mcp`,
      }] : []),
      { source: "/oauth/:path*", destination: `${api}/oauth/:path*` },
      {
        source: "/.well-known/oauth-authorization-server",
        destination: `${api}/.well-known/oauth-authorization-server`,
      },
      {
        source: "/.well-known/oauth-protected-resource",
        destination: `${api}/.well-known/oauth-protected-resource`,
      },
      // Admetos event bus deliveries (Scalar deal events for Revenue). The
      // manifest names this marketer.sh URL; the body is forwarded byte for
      // byte, so the signature over it still verifies at the API.
      {
        source: "/api/v1/revenue/sources/scalar/events",
        destination: `${api}/api/v1/revenue/sources/scalar/events`,
      },
      // Admetos Accounts membership changes (member.removed, role_changed).
      {
        source: "/api/v1/admetos/events",
        destination: `${api}/api/v1/admetos/events`,
      },
      // The hosted MCP endpoint the manifest declares (mcp.url), which the
      // Admetos MCP gateway federates. Stateless JSON, bearer auth.
      {
        source: "/api/mcp",
        destination: `${api}/api/mcp`,
      },
    ];
  },

  async redirects() {
    return [
      {
        source: "/company",
        destination: "/about",
        permanent: true,
      },
      // The app is four places: Brief, Campaigns, Calendar and Library
      // (lib/places.ts). Pages that became views of a place keep their
      // addresses working. Temporary (307) while the places settle.
      { source: "/dashboard", destination: "/niches", permanent: false },
      { source: "/queue", destination: "/calendar?view=queue", permanent: false },
      { source: "/scheduled", destination: "/calendar?view=posts", permanent: false },
      { source: "/ads", destination: "/campaigns?view=ads", permanent: false },
      { source: "/ads/campaigns", destination: "/campaigns?view=ads", permanent: false },
    ];
  },
};

module.exports = nextConfig;
