"use client";

import { useEffect } from "react";

/**
 * umami 统计/回放脚本的运行时注入器。
 *
 * 背景（2026-12-05）：直接用 <script defer> 放在 layout 里，脚本会在 React
 * hydration 之前执行并修改 DOM（umami tracker），生产构建触发 React #418
 * 「Hydration failed」，首页/估值/看板控制台每天报错。改为 useEffect 在
 * hydration 完成后再注入，语义不变（页面加载仍会记一次 pageview）。
 */
export function Analytics({
  websiteId,
  src,
  recorderSrc,
}: {
  websiteId: string;
  src: string;
  recorderSrc?: string;
}) {
  useEffect(() => {
    if (!websiteId || !src) return;
    const urls = [src];
    if (recorderSrc && recorderSrc !== src) urls.push(recorderSrc);
    const appended: HTMLScriptElement[] = [];
    for (const url of urls) {
      const el = document.createElement("script");
      el.src = url;
      el.defer = true;
      el.dataset.websiteId = websiteId;
      document.body.appendChild(el);
      appended.push(el);
    }
    return () => {
      for (const el of appended) el.remove();
    };
  }, [websiteId, src, recorderSrc]);

  return null;
}
