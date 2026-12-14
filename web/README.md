# web

Next.js (App Router) UI for marketer. Clerk handles auth and forwards
the session JWT to the Modal-hosted FastAPI backend.

## Setup

```bash
cp .env.local.example .env.local
# fill Clerk keys + the Modal API URL
npm install
npm run dev
```

## Pages

- `/` - landing.
- The signed-in app is four places plus Settings (`lib/places.ts`):
  - Brief, `/home`: start a campaign and see what needs you.
  - Campaigns, `/campaigns`: campaigns (ad campaigns are its Ads view), with
    channels, articles, SEO audit and revenue proof in its header menu.
  - Calendar, `/calendar`: the calendar, the render queue (`?view=queue`) and
    scheduled posts (`?view=posts`).
  - Library, `/library`: assets, templates and kits, and the tools that make
    new assets in its header menu.
  - `/dashboard`, `/queue`, `/scheduled`, `/ads` and `/ads/campaigns` redirect
    into these (`next.config.js`).

## API client

`lib/api.ts` - server-side `fetch` wrapper that attaches the Clerk JWT.
