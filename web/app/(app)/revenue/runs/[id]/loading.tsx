import { Skeleton } from "@/components/ui/skeleton";
import { LoadingRows } from "@/components/revenue/kit";

export default function RevenueListLoading() {
  return (
    <div className="space-y-8">
      <div className="space-y-2">
        <Skeleton className="h-8 w-64 max-w-full" />
        <Skeleton className="h-4 w-80 max-w-full" />
      </div>
      <LoadingRows rows={6} />
    </div>
  );
}
