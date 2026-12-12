import { useEffect, useRef, useState } from "react";
import { Activity, Loader2, Play, Power, PowerOff, Send, UploadCloud } from "lucide-react";
import { toast } from "sonner";
import { enginesApi, type EngineManifest, type EngineProfile, type EngineReport, type TestTask } from "@/api/engines";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { checkInfo, engineStateInfo, inferenceMatches, isTerminalTask, testTaskInfo } from "@/lib/engineStatus";

type Props = { profile: EngineProfile; manifest: EngineManifest; onChanged: () => void };
type Busy = null | "health" | "apply" | "load" | "unload" | "test";

const POLL_MS = 3000;

/** 一份檢查報告（分項 PASS／FAIL／WARN／BLOCKED／NOT_RUN）。 */
function ReportView({ report }: { report: EngineReport }) {
  return (
    <div className="grid gap-2">
      {report.items.map((item) => (
        <div key={item.id} className="flex flex-wrap items-start gap-2 text-sm">
          <Badge variant={checkInfo(item.status).tone}>{checkInfo(item.status).label}</Badge>
          <span className="font-medium">{item.label}</span>
          <span className="min-w-0 break-all text-[var(--admin-muted)]" data-no-convert={item.id === "runtime_api" ? true : undefined}>{item.message}</span>
        </div>
      ))}
    </div>
  );
}

/**
 * 引擎運行狀態與模型連線／推論測試。所有按鈕都呼叫真實後端：
 * 測試連線分項檢查 Controller／GPU／Runtime／模型；啟動與停止經 GPU Lease；推論測試建立真實任務。
 */
export function EngineRuntimePanel({ profile, manifest, onChanged }: Props) {
  /* busy 進行中的動作；state／report 最近一次後端回報；task 推論測試任務；prompt 測試提示詞 */
  const [busy, setBusy] = useState<Busy>(null);
  const [state, setState] = useState<string | null>(null);
  const [report, setReport] = useState<EngineReport | null>(null);
  const [task, setTask] = useState<TestTask | null>(null);
  const [prompt, setPrompt] = useState("");
  const timer = useRef<number | null>(null);
  const runnable = profile.compatibility?.compatible !== false;

  const generation = useRef(0);
  const image = manifest.capability === "image";
  useEffect(() => () => {
    generation.current++;
    if (timer.current !== null) window.clearTimeout(timer.current);
  }, []);

  const run = async (kind: Exclude<Busy, null>, action: () => Promise<EngineReport>, pending: string) => {
    setBusy(kind);
    setState(pending);
    try {
      const result = await action();
      setReport(result);
      setState(result.state);
      if (result.ok) toast.success(engineStateInfo(result.state).label);
      else toast.error(engineStateInfo(result.state).label);
      onChanged();
    } catch (err) {
      setState(null);
      toast.error(err instanceof Error ? err.message : "操作失敗");
    } finally {
      setBusy(null);
    }
  };

  const apply = async () => {
    setBusy("apply");
    try {
      await enginesApi.apply(profile.id);
      toast.success("已套用到 Engine Controller 與本機渠道");
      onChanged();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "套用失敗");
    } finally {
      setBusy(null);
    }
  };

  const poll = (taskId: number, model: string, epoch: number) => {
    timer.current = window.setTimeout(async () => {
      try {
        const next = await enginesApi.testTask(taskId);
        if (epoch !== generation.current) return;
        if (!inferenceMatches(next, taskId, model)) {
          setBusy(null);
          setTask(null);
          setState("INFERENCE_FAILED");
          toast.error("任務或模型不符，或未收到生成檔案");
          return;
        }
        setTask(next);
        if (isTerminalTask(next.status)) {
          setBusy(null);
          setState(next.status === "succeeded" ? "RUNNING" : "INFERENCE_FAILED");
          if (next.status === "succeeded") toast.success("推論測試成功");
          else toast.error(next.error || "推論測試失敗");
          return;
        }
      } catch (err) {
        if (epoch !== generation.current) return;
        toast.error(err instanceof Error ? err.message : "查詢測試任務失敗");
      }
      poll(taskId, model, epoch);
    }, POLL_MS);
  };

  const testInference = async () => {
    const epoch = generation.current;
    setBusy("test");
    setTask(null);
    setState("INFERRING");
    try {
      const created = await enginesApi.testInference(profile.id, { prompt: prompt.trim() || undefined, duration: 2 });
      if (epoch !== generation.current) return;
      toast.info(`已建立測試任務 #${created.task_id}（模型 ${created.model_id}）`);
      poll(created.task_id, created.model_id, epoch);
    } catch (err) {
      if (epoch !== generation.current) return;
      setBusy(null);
      setState("INFERENCE_FAILED");
      toast.error(err instanceof Error ? err.message : "無法建立測試任務");
    }
  };

  const info = engineStateInfo(state);
  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm text-[var(--admin-muted)]">目前狀態</span>
        {state ? <Badge variant={info.tone}>{info.label}</Badge> : <Badge variant="outline">尚未檢查</Badge>}
        {!runnable ? <Badge variant="warning">此模型尚無可執行的 Adapter／Runtime，無法啟動或推論</Badge> : null}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" disabled={!!busy || !runnable} onClick={() => void run("health", () => enginesApi.health(profile.id), "VALIDATING")}>
          {busy === "health" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Activity className="h-4 w-4" />}測試連線
        </Button>
        <Button variant="secondary" disabled={!!busy || !runnable} onClick={() => void apply()}>
          {busy === "apply" ? <Loader2 className="h-4 w-4 animate-spin" /> : <UploadCloud className="h-4 w-4" />}套用到 Controller
        </Button>
        <Button disabled={!!busy || !runnable} onClick={() => void run("load", () => enginesApi.load(profile.id), "LOADING")}>
          {busy === "load" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Power className="h-4 w-4" />}啟動引擎並載入
        </Button>
        <Button variant="outline" disabled={!!busy || !runnable} onClick={() => void run("unload", () => enginesApi.unload(profile.id), "UNLOADING")}>
          {busy === "unload" ? <Loader2 className="h-4 w-4 animate-spin" /> : <PowerOff className="h-4 w-4" />}停止引擎並卸載
        </Button>
      </div>
      <p className="text-xs text-[var(--admin-muted)]">
        啟動與卸載都經由 GPU Lease（與正式任務共用同一個 GPU 排程），推論進行中時會拒絕卸載。
        {manifest.runtime.kind === "sdcpp-server" ? "sd.cpp 啟動後會在第一次推論時才讀入權重，載入時間會算在第一次推論內。" : ""}
      </p>
      {report ? <div className="rounded-xl border border-[var(--admin-border)] p-4"><ReportView report={report} /></div> : null}

      {!image || manifest.adapter_id === "comfyui.image.v1" ? (
        <div className="grid gap-3 rounded-xl border border-[var(--admin-border)] p-4">
          <div className="text-sm font-semibold">{image ? "圖片推論測試（真實任務）" : "影片推論測試（真實任務）"}</div>
          {image && <p className="text-sm">請先載入 ComfyUI。自動選模須與目前設定檔一致，才會送出任務。</p>}
          <div className="flex flex-wrap gap-2">
            <Input className="min-w-64 flex-1" value={prompt} onChange={(event) => setPrompt(event.target.value)} placeholder={image ? "文生圖提示詞（2K，1:1，單張）" : "測試提示詞（2 秒 480p）"} />
            <Button disabled={!!busy || !runnable} onClick={() => void testInference()}>
              {busy === "test" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}測試推論
            </Button>
          </div>
          {task ? (
            <div className="grid gap-2 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant={testTaskInfo(task.status).tone}>{testTaskInfo(task.status).label}</Badge>
                <span>任務 #{task.task_id}</span>
                {task.provider_task_id ? <span className="text-[var(--admin-muted)]" data-no-convert>上游 {task.provider_task_id}</span> : null}
                {task.provider_status ? <span className="text-[var(--admin-muted)]">上游狀態 {task.provider_status}</span> : null}
              </div>
              {task.error ? <p className="text-[#aa3d37]">{task.error}</p> : null}
              {task.status === "succeeded" && task.urls[0] ? image ? (
                <img className="max-h-72 rounded-lg object-contain" src={task.urls[0]} alt="推論測試圖片" />
              ) : (
                <video className="max-h-72 w-full rounded-lg bg-black" src={task.urls[0]} controls preload="metadata">
                  <track kind="captions" />
                </video>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : (
        <p className="text-sm text-[var(--admin-muted)]"><Play className="mr-1 inline h-4 w-4" />此圖片引擎尚未支援自動選模測試。</p>
      )}
    </div>
  );
}
