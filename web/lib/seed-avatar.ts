// A row's avatar, drawn here from its id: two hues and an angle hashed from
// the seed, as an SVG data URI. Nothing leaves the browser, so no third party
// learns which records a person is looking at.

function hash(seed: string): number {
  // FNV-1a, 32 bit.
  let h = 0x811c9dc5;
  for (let i = 0; i < seed.length; i++) {
    h ^= seed.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

export function seedAvatar(seed: string): string {
  const h = hash(seed);
  const from = h % 360;
  const to = (from + 40 + ((h >>> 9) % 100)) % 360;
  const angle = (h >>> 17) % 360;
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">` +
    `<defs><linearGradient id="g" gradientTransform="rotate(${angle} .5 .5)">` +
    `<stop offset="0" stop-color="hsl(${from} 70% 62%)"/>` +
    `<stop offset="1" stop-color="hsl(${to} 70% 48%)"/>` +
    `</linearGradient></defs><rect width="32" height="32" fill="url(#g)"/></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}
