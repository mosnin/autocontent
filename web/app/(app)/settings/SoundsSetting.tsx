"use client";

import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { setSoundsEnabled, useSoundsEnabled } from "@/lib/sounds";

export function SoundsSetting() {
  const enabled = useSoundsEnabled();
  return (
    <div className="flex items-center justify-between gap-4">
      <Label htmlFor="sounds">
        Sounds
      </Label>
      <Switch id="sounds" checked={enabled} onCheckedChange={setSoundsEnabled} />
    </div>
  );
}
