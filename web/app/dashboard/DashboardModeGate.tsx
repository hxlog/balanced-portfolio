"use client";

import { useCallback, useEffect, useState, useTransition } from "react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { DashboardToc, type TocItem } from "@/components/DashboardToc";
import { ModeSwitch } from "@/app/builder/ModeSwitch";
import { modeFromQuery, modeHref, type PageMode } from "@/lib/basket-mode";
import DashboardClient from "./DashboardClient";
import { DashboardBaskets } from "./DashboardBaskets";
import { DashboardContentSkeleton } from "./DashboardSkeleton";

const BASKET_TOC_ITEMS: TocItem[] = [
  { id: "baskets", label: "篮子方案" },
  { id: "baskets-guide", label: "权限与口径" },
];

/**
 * Dashboard 顶层模式 shell：
 * - 模式切换左对齐，内容区沿用统一左侧 DashboardToc（桌面）；
 * - 一篮子模式同样有左侧目录与相同内容列起点；
 * - 局部 shell 切换不丢 URL 参数，保留前进/后退同步与骨架回退。
 */
export function DashboardModeGate({
  mode: initialMode,
  initialDemo,
}: {
  mode: PageMode;
  initialDemo: Parameters<typeof DashboardClient>[0]["initialDemo"];
}) {
  const [mode, setMode] = useState<PageMode>(initialMode);
  const [contentMode, setContentMode] = useState<PageMode>(initialMode);
  const [, startTransition] = useTransition();

  useEffect(() => {
    const onPopState = () => {
      const next = modeFromQuery(new URLSearchParams(window.location.search));
      setMode(next);
      startTransition(() => setContentMode(next));
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const handleSelect = useCallback(
    (next: PageMode) => {
      if (next === mode) return;
      setMode(next);
      startTransition(() => setContentMode(next));
      if (typeof window !== "undefined") {
        const params = new URLSearchParams(window.location.search);
        window.history.pushState(
          null,
          "",
          modeHref("/dashboard", params.toString(), next),
        );
      }
    },
    [mode],
  );

  return (
    <div className="min-h-screen bg-background text-foreground">

      <div className="mx-auto w-full max-w-[1600px] px-4 pt-5 sm:px-6">
        <div className="flex flex-col gap-3 lg:pl-[12.5rem]">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex min-w-0 items-center">
              <ModeSwitch
                mode={mode}
                basePath="/dashboard"
                onSelect={handleSelect}
                ariaLabel="Dashboard 视图模式"
              />
            </div>
            {mode === "basket" ? (
              <Button
                asChild
                size="sm"
                className="h-9 w-fit rounded-lg px-3.5 text-xs"
              >
                <Link href="/builder?mode=basket" prefetch>
                  新建篮子
                </Link>
              </Button>
            ) : null}
          </div>
        </div>
      </div>

      {contentMode === "basket" ? (
        <div className="mx-auto w-full max-w-[1600px] px-4 pb-12 pt-4 sm:px-6">
          <div className="flex gap-6">
            <DashboardToc items={BASKET_TOC_ITEMS} />
            <div className="min-w-0 flex-1">
              <DashboardBaskets />
            </div>
          </div>
        </div>
      ) : contentMode === "quadrant" ? (
        <DashboardClient initialDemo={initialDemo} />
      ) : (
        <DashboardContentSkeleton />
      )}
    </div>
  );
}
