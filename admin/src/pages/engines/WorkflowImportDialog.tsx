import { useEffect, useMemo, useState } from "react";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { workflowsApi, type ObjectInfoResponse } from "@/api/workflows";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { importWorkflow, type ImportProblem } from "@/lib/neko/workflowImport";
import { buildImportBody, suggestMapping, validateMapping, type ApiPromptMap, type WorkflowMapping } from "@/lib/workflowMapping";
import { WorkflowMappingEditor } from "./WorkflowMappingEditor";

/** 匯入 Workflow：貼上或選擇 API JSON／UI JSON → 以 Neko 編譯與驗證 → 確認錨點映射 → 送出待審核。 */
export function WorkflowImportDialog({ onOpenChange, onImported }: { onOpenChange: (open: boolean) => void; onImported: () => void }) {
  const [info, setInfo] = useState<ObjectInfoResponse | null>(null);
  const [infoError, setInfoError] = useState("");
  const [text, setText] = useState("");
  const [workflowId, setWorkflowId] = useState("");
  const [name, setName] = useState("");
  const [parsed, setParsed] = useState<{ format: "api" | "litegraph"; prompt: ApiPromptMap } | null>(null);
  const [problems, setProblems] = useState<ImportProblem[]>([]);
  const [mapping, setMapping] = useState<WorkflowMapping | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    workflowsApi.objectInfo().then(setInfo).catch((err) => setInfoError(err instanceof Error ? err.message : "無法取得 ComfyUI 節點清單"));
  }, []);

  const objectInfo = info?.object_info ?? {};
  const localProblems = useMemo(() => (parsed && mapping ? validateMapping(workflowId, parsed.prompt, mapping) : []), [parsed, mapping, workflowId]);

  const parse = () => {
    setParsed(null); setMapping(null); setProblems([]);
    let raw: unknown;
    try { raw = JSON.parse(text); } catch { setProblems([{ code: "INVALID_WORKFLOW", message: "不是有效的 JSON" }]); return; }
    const result = importWorkflow(raw, objectInfo);
    setProblems(result.problems);
    if (result.ok && result.prompt && result.format !== "unknown") {
      setParsed({ format: result.format, prompt: result.prompt as ApiPromptMap });
      setMapping(suggestMapping(result.prompt as ApiPromptMap, objectInfo));
    }
  };

  const readFile = async (file: File | undefined) => {
    if (!file) return;
    if (file.size > 4 * 1024 * 1024) { toast.error("檔案超過 4 MiB"); return; }
    setText(await file.text());
    if (!workflowId) setWorkflowId(file.name.replace(/\.json$/i, "").toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 64));
  };

  const submit = async () => {
    if (!parsed || !mapping) return;
    setSaving(true);
    try {
      const row = await workflowsApi.importWorkflow(buildImportBody(workflowId, name || workflowId, parsed.format, parsed.prompt, mapping));
      toast.success(`已匯入 ${row.key}，等待審核`);
      onImported();
      onOpenChange(false);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "匯入失敗");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-3xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>匯入 ComfyUI Workflow</DialogTitle>
          <DialogDescription>支援 ComfyUI 的 API JSON（Export (API)）與 UI JSON（Workflow）。匯入後為「待審核」，核准並啟用前不會被任何任務使用。</DialogDescription>
        </DialogHeader>
        {infoError ? <p className="text-sm text-[#aa3d37]">{infoError}</p> : null}
        {info && !info.online ? <p className="rounded-xl border border-[#e3c98f] bg-[#fbf3de] p-3 text-sm text-[#8e621d]">ComfyUI 目前沒有回應，無法驗證 Workflow 與節點。請先啟動 ComfyUI Runtime。</p> : null}
        {info?.online ? <p className="text-xs text-[var(--admin-muted)]" data-no-convert>ComfyUI {info.runtime}・{info.node_count} 個節點・受信任自訂節點：{info.trusted_custom_nodes.join(", ") || "（無）"}</p> : null}

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="grid gap-1.5"><Label htmlFor="wf-id">Workflow ID</Label><Input id="wf-id" value={workflowId} onChange={(e) => setWorkflowId(e.target.value)} placeholder="例如 my-h3-edit" /></div>
          <div className="grid gap-1.5"><Label htmlFor="wf-name">顯示名稱</Label><Input id="wf-name" value={name} onChange={(e) => setName(e.target.value)} /></div>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="wf-file">選擇 JSON 檔案，或貼上內容</Label>
          <input id="wf-file" type="file" accept=".json,application/json" onChange={(e) => void readFile(e.target.files?.[0])} className="text-sm" />
          <textarea className="min-h-32 rounded-xl border border-[var(--admin-border)] p-2 font-mono text-xs" value={text} onChange={(e) => setText(e.target.value)} placeholder="{ ... }" aria-label="Workflow JSON" />
          <div><Button type="button" onClick={parse} disabled={!text.trim() || !info?.online}>驗證並分析</Button></div>
        </div>

        {problems.length ? (
          <div className="grid gap-1 rounded-xl border border-[#e0b4b0] bg-[#fbeceb] p-3 text-sm text-[#aa3d37]" role="alert">
            <strong>Workflow 無法匯入（已拒絕，未猜測修正）</strong>
            {problems.slice(0, 20).map((p, i) => <span key={i} data-no-convert>{p.code}{p.node ? `（節點 ${p.node}）` : ""}：{p.message}</span>)}
            <span className="text-xs">若為 UI JSON 無法轉換，請改從 ComfyUI 的「Export (API)」匯出 API JSON 再匯入。</span>
          </div>
        ) : null}

        {parsed && mapping ? (
          <>
            <p className="text-sm text-[#2f6b3a]">已通過驗證（{parsed.format === "api" ? "API JSON" : "UI JSON，已由 Neko 編譯"}，{Object.keys(parsed.prompt).length} 個節點）。請確認錨點映射：</p>
            <WorkflowMappingEditor prompt={parsed.prompt} objectInfo={objectInfo} mapping={mapping} onChange={setMapping} />
            {localProblems.length ? <ul className="list-disc pl-5 text-sm text-[#aa3d37]">{localProblems.map((p) => <li key={p}>{p}</li>)}</ul> : null}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>取消</Button>
              <Button type="button" onClick={() => void submit()} disabled={saving || localProblems.length > 0}>
                {saving ? <Loader2 className="size-4 animate-spin" /> : null}送出審核
              </Button>
            </div>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
