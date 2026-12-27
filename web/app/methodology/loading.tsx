import { LoadingRegion } from "@/components/ui/loading";
import { Skeleton, SkeletonText } from "@/components/ui/skeleton";

/** /methodology loading：左侧目录 + 五篇文章阅读栏骨架（与页面的 DashboardToc 布局一致）。 */
export default function MethodologyLoading() {
  return (
    <LoadingRegion label="方法论文档正在加载" className="w-full flex-1">
      <div className="mx-auto flex max-w-6xl items-start gap-10 px-4 py-10 sm:px-6 sm:py-14 lg:gap-16">
        <div className="hidden w-44 shrink-0 space-y-2 lg:block">
          <Skeleton className="h-4 w-20" />
          {Array.from({ length: 5 }).map((_, i) => (
            <Skeleton key={i} className="h-4 w-full" />
          ))}
        </div>
        <div className="min-w-0 flex-1 space-y-8">
          <Skeleton className="h-10 w-72 max-w-full" />
          <SkeletonText lines={3} />
          {Array.from({ length: 3 }).map((_, i) => (
            <div key={i} className="space-y-3">
              <Skeleton className="h-7 w-48" />
              <Skeleton className="h-64 rounded-xl" />
              <SkeletonText lines={3} />
            </div>
          ))}
        </div>
      </div>
    </LoadingRegion>
  );
}
