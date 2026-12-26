import type { Metadata } from "next";
import { Suspense } from "react";
import { McpPortalClient } from "@/lib/mcp/McpPortalClient";

export const metadata: Metadata = {
  title: "MCP 服务与 AI-Native 数据接口",
  description:
    "Balanced Portfolio 公开金融数据 MCP 服务（仅用于研究与学习）：覆盖 A 股、指数估值与 MVI、公募基金数据，支持 Claude Code、Codex 与 DeepSeek Harness。",
};

export default function McpPage() {
  return (
    <Suspense
      fallback={
        <div className="container mx-auto max-w-[1400px] px-4 py-8 text-sm text-muted-foreground">
          正在加载 MCP 控制台...
        </div>
      }
    >
      <McpPortalClient />
    </Suspense>
  );
}
