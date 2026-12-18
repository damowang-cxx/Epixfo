"use client";

import { useEffect, useState } from "react";
import { Play, RadioTower, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PageHeader } from "@/components/ui/page-header";
import { Panel } from "@/components/ui/panel";
import { apiClient } from "@/lib/client-api";

type ForcedScan = {
  status: "queued" | "running" | "completed" | "failed";
  total: number | null;
  successful: number;
  partial: number;
  failed: number;
  skipped: number;
  error: string | null;
};

const forcedScanPath = "/monitor/forced-scan";
const forcedScanStatus: Record<ForcedScan["status"], string> = {
  queued: "等待当前查询结束",
  running: "正在重查",
  completed: "重查完成",
  failed: "重查已中断"
};

export default function MonitorPage() {
  const [limit, setLimit] = useState("50");
  const [processed, setProcessed] = useState<number | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [forcedScan, setForcedScan] = useState<ForcedScan | null>(null);
  const [startingForcedScan, setStartingForcedScan] = useState(false);
  const [forcedError, setForcedError] = useState("");
  const forcedScanActive = forcedScan?.status === "queued" || forcedScan?.status === "running";
  const forcedProcessed = forcedScan
    ? forcedScan.successful + forcedScan.partial + forcedScan.failed + forcedScan.skipped
    : 0;

  useEffect(() => {
    if (startingForcedScan) return;
    let cancelled = false;
    let timer: number | undefined;

    async function readProgress() {
      try {
        const result = await apiClient.get<ForcedScan | null>(forcedScanPath);
        if (cancelled) return;
        setForcedScan(result);
      } catch {
        // Keep the last result visible and retry on the next poll.
      }
      if (!cancelled) timer = window.setTimeout(readProgress, 4000);
    }

    void readProgress();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [startingForcedScan]);

  async function runMonitor() {
    setRunning(true);
    setError("");
    try {
      const result = await apiClient.post<{ processed: number }>(`/monitor/due-waybills/run?limit=${encodeURIComponent(limit)}`);
      setProcessed(result.processed);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "触发监控失败");
    } finally {
      setRunning(false);
    }
  }

  async function startForcedScan() {
    setStartingForcedScan(true);
    setForcedError("");
    try {
      setForcedScan(await apiClient.post<ForcedScan>(forcedScanPath));
    } catch (exc) {
      setForcedError(exc instanceof Error ? exc.message : "启动批量重查失败");
    } finally {
      setStartingForcedScan(false);
    }
  }

  return (
    <>
      <PageHeader title="监控任务" description="扫描到期提单或立即重查全部监控提单" />
      <div className="grid gap-4 lg:grid-cols-[420px_1fr]">
        <Panel title="手动扫描">
          <div className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="limit">单次处理上限</Label>
              <Input id="limit" type="number" min={1} max={500} value={limit} onChange={(event) => setLimit(event.target.value)} />
            </div>
            <Button onClick={runMonitor} disabled={running || startingForcedScan || forcedScanActive}>
              <Play className="h-4 w-4" />
              {running ? "扫描中..." : "运行扫描"}
            </Button>
            {processed !== null ? (
              <div className="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-700">
                本次处理 {processed} 票到期提单。
              </div>
            ) : null}
            {error ? <div className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div> : null}
          </div>
        </Panel>
        <Panel title="批量强制重查">
          <div className="space-y-4">
            <p className="text-sm text-slate-700">
              无需等待下次查询时间，重查所有开启监控且未提取、未作废的提单。离开页面后，后端会继续查询。
            </p>
            <Button onClick={startForcedScan} disabled={startingForcedScan || forcedScanActive}>
              <RefreshCw className="h-4 w-4" />
              {startingForcedScan ? "提交中..." : "强制重查全部"}
            </Button>
            {forcedScan ? (
              <div role="status" className="space-y-1 rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-700">
                <div className="font-medium">
                  {forcedScanStatus[forcedScan.status]}
                  {forcedScan.total !== null ? ` · ${forcedProcessed} / ${forcedScan.total} 票` : ""}
                </div>
                {forcedScan.total !== null ? (
                  <div>
                    成功 {forcedScan.successful} 票，部分成功 {forcedScan.partial} 票，失败 {forcedScan.failed} 票，跳过 {forcedScan.skipped} 票
                  </div>
                ) : null}
                {forcedScan.error ? <div className="text-red-700">{forcedScan.error}</div> : null}
              </div>
            ) : null}
            {forcedError ? <div role="alert" className="rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">{forcedError}</div> : null}
          </div>
        </Panel>
        <div className="lg:col-span-2">
          <Panel title="调度说明">
            <div className="space-y-3 text-sm leading-6 text-slate-700">
              <div className="flex gap-2">
                <RadioTower className="mt-1 h-4 w-4 shrink-0 text-purple-700" />
                <p>后端调度由配置项 <span className="font-mono text-slate-900">ENABLE_MONITOR_SCHEDULER</span> 控制，可在自动航班查询设置中查看当前状态。</p>
              </div>
              <p>手动扫描会调用后端 <span className="font-mono text-slate-900">/monitor/due-waybills/run</span>，扫描 <span className="font-mono text-slate-900">next_query_at &lt;= now()</span> 的提单，并走同一套查询快照、生命周期和异常规则。</p>
            </div>
          </Panel>
        </div>
      </div>
    </>
  );
}
