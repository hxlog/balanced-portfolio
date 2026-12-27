import { LoadingRegion } from "@/components/ui/loading";
import { Skeleton } from "@/components/ui/skeleton";

/** /crypto loading：对齐当前页面（左侧 ToC + 合约市场 / 全市场 OI / 因子 IC + 宏观相关性）。 */
export default function CryptoLoading() {
  return (
    <LoadingRegion label="加密货币看板正在加载" className="min-h-screen bg-background text-foreground">
      <div className="mx-auto w-full max-w-[1600px] px-4 pb-16 pt-7 sm:px-6 sm:pt-9 lg:px-8">
        <div className="flex flex-wrap items-end justify-between gap-3 border-b border-border pb-4">
          <div className="space-y-2">
            <Skeleton className="h-8 w-44 sm:h-9" />
            <Skeleton className="h-3.5 w-72 max-w-full" />
          </div>
          <Skeleton className="h-6 w-24 rounded-full" />
        </div>

        <div className="mt-6 flex gap-8">
          <div className="hidden w-44 shrink-0 lg:block">
            <Skeleton className="h-48 rounded-lg" />
          </div>
          <div className="min-w-0 flex-1 space-y-10">
            <div className="space-y-4">
              <Skeleton className="h-7 w-56" />
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
                {Array.from({ length: 4 }).map((_, index) => (
                  <Skeleton key={index} className="h-24 rounded-xl" />
                ))}
              </div>
              <Skeleton className="h-[380px] rounded-xl" />
              <Skeleton className="h-[260px] rounded-xl" />
            </div>
            <div className="space-y-4">
              <Skeleton className="h-7 w-52" />
              <Skeleton className="h-[340px] rounded-xl" />
              <Skeleton className="h-[220px] rounded-xl" />
            </div>
            <div className="space-y-4 border-t border-border pt-6">
              <Skeleton className="h-7 w-40" />
              <Skeleton className="h-[420px] rounded-xl" />
            </div>
          </div>
        </div>
      </div>
    </LoadingRegion>
  );
}
