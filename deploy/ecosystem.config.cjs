/**
 * PM2 进程配置
 * 用法: APP_ROOT=/opt/balanced-portfolio pm2 start deploy/ecosystem.config.cjs
 */
const path = require("path");

const ROOT = process.env.APP_ROOT || path.join(__dirname, "..");
const VENV_PY = path.join(ROOT, ".venv", process.platform === "win32" ? "Scripts" : "bin", "python");
const VENV_UVICORN = path.join(ROOT, ".venv", process.platform === "win32" ? "Scripts" : "bin", "uvicorn");
const VENV_CELERY = path.join(ROOT, ".venv", process.platform === "win32" ? "Scripts" : "bin", "celery");

// 2026-12-02 运维优化：旧 bp-ingest 小时级全量调度器已退役（由 bp-etl + /etc/cron.d + Celery beat 取代），
// 避免与统一 ETL 重复抓取并降低常驻内存。
module.exports = {
  apps: [
    {
      name: "bp-api",
      cwd: ROOT,
      script: VENV_UVICORN,
      args: "bp_api.main:app --host 127.0.0.1 --port 8000",
      interpreter: "none",
      autorestart: true,
      max_restarts: 10,
      min_uptime: "10s",
      max_memory_restart: "350M",
      env: {
        NODE_ENV: "production",
      },
    },
    {
      name: "bp-web",
      cwd: path.join(ROOT, "web"),
      script: "npm",
      args: "run start",
      interpreter: "none",
      autorestart: true,
      max_restarts: 10,
      min_uptime: "10s",
      max_memory_restart: "400M",
      env: {
        NODE_ENV: "production",
        NODE_OPTIONS: "--max-old-space-size=512",
        PORT: "3000",
        BP_API_BASE: process.env.BP_API_BASE || "http://127.0.0.1:8000",
        BP_SITE_URL: process.env.BP_SITE_URL || "http://localhost:3000",
        // 内部缓存失效令牌：估值/加密采集任务落库后调用 /api/revalidate/*
        BP_INTERNAL_REVALIDATE_TOKEN: process.env.BP_INTERNAL_REVALIDATE_TOKEN || "",
        // Next → FastAPI 内部头（X-Internal-Secret）；须与 FastAPI 的 BP_INTERNAL_SECRET 同值
        BP_INTERNAL_SECRET: process.env.BP_INTERNAL_SECRET || "",
        // umami 埋点: 由 deploy.sh 的 `set -a; source .env` 注入, 此处显式透传便于排查
        BP_UMAMI_WEBSITE_ID: process.env.BP_UMAMI_WEBSITE_ID || "",
        BP_UMAMI_SRC: process.env.BP_UMAMI_SRC || "",
        BP_UMAMI_RECORDER_SRC: process.env.BP_UMAMI_RECORDER_SRC || "",
      },
    },
    {
      name: "bp-worker",
      cwd: ROOT,
      script: VENV_CELERY,
      args: `-A bp_api.workers.celery_app.celery_app worker --loglevel=INFO --concurrency=${process.env.BP_CELERY_CONCURRENCY || "2"}`,
      interpreter: "none",
      autorestart: true,
      max_restarts: 10,
      min_uptime: "30s",
      max_memory_restart: "300M",
      env: {
        NODE_ENV: "production",
      },
    },
    {
      // 统一行情 ETL：收盘后波次抓取 + 无限追赶（BP_ETL_MODE=off/shadow/on 控制）
      name: "bp-etl",
      cwd: ROOT,
      script: VENV_PY,
      args: "-m bp_etl service",
      interpreter: "none",
      autorestart: true,
      max_restarts: 10,
      min_uptime: "30s",
      max_memory_restart: "300M",
      env: {
        NODE_ENV: "production",
      },
    },
    {
      // Celery beat: 每 20 分钟巡检排队就绪组合的 T-1 自动更新。
      // 无 Redis 时可停用(bp-ingest 内已有 20 分钟兜底巡检)。
      name: "bp-beat",
      cwd: ROOT,
      script: VENV_CELERY,
      args: "-A bp_api.workers.celery_app.celery_app beat --loglevel=INFO",
      interpreter: "none",
      autorestart: true,
      max_restarts: 10,
      min_uptime: "30s",
      max_memory_restart: "300M",
      env: {
        NODE_ENV: "production",
      },
    },
  ],
};