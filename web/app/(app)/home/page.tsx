import { HomeHub } from "@/components/hub/home-hub";

export const dynamic = "force-dynamic";

// Brief: the first of the four places (lib/places.ts). Start a campaign
// and see what needs you.
export default function HomePage() {
  return <HomeHub />;
}
