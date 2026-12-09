import { useCallback, useEffect, useState } from "react";
import { Loader2, Plus, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { workflowsApi, type WorkflowList, type WorkflowVersion } from "@/api/workflows";
import { PageSection } from "@/components/admin/PageSection";
import { PaginationBar } from "@/components/PaginationBar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { EmptyState, PageHeader } from "@/components/ui/page";
import { Switch } from "@/components/ui/switch";
import { TASK_CATEGORIES } from "@/lib/workflowMapping";
import { WorkflowImportDialog } from "./WorkflowImportDialog";
import { WorkflowParamPreview } from "./WorkflowParamPreview";

const STATUS: Record<string, { label: string; variant: "success" | "warning" | "secondary" | "destructive" | "info" }> = {
  BUILTIN: { label: "內建", variant: "info" },
  PENDING_REVIEW: { label: "待審核", variant: "warning" },
  APPROVED: { label: "已核准", variant: "success" },
  REJECTED: { label: "已拒絕", variant: "destructive" },
};

/** 單一版本的詳情與審核對話框：參數表單預覽、依賴／節點信任報告、核准或拒絕。 */
function VersionDialog({ item, onClose, onChanged }: { item: WorkflowVersion; onClose: () => void; onChanged: () => void }) {
  const [detail, setDetail] = useState<WorkflowVersion>(item);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (item.status !== "BUILTIN") workflowsApi.detail(item.workflow_id, item.version).then(setDetail).catch(() => undefined);
  }, [item]);
  const run = async (action: () => Promise<unknown>, done: string) => {
    setBusy(true);
    try { await action(); toast.success(done); onChanged(); onClose(); } catch (err) { toast.error(err instanceof Error ? err.message : "操作失敗"); } finally { setBusy(false); }
  };
  const report = detail.import_report;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle data-no-convert>{detail.key}</DialogTitle>
          <DialogDescription>{TASK_CATEGORIES.find((c) => c.value === detail.task_category)?.label ?? detail.task_category}・對應模型 <span data-no-convert>{detail.served_model_ids?.join(", ")}</span></DialogDescription>
        </DialogHeader>
        <WorkflowParamPreview parameters={detail.parameters ?? {}} />
        <div className="grid gap-1 text-sm">
          <strong>相容 LoRA</strong>
          <span data-no-convert>{detail.lora_policy?.compatible_loras?.join(", ") || "（無）"}</span>
          <strong className="mt-2">必要模型</strong>
          {(detail.required_models ?? []).map((m) => <span key={`${m.node}${m.input}`} data-no-convert>{m.role}（{m.folder}）：節點 {m.node}</span>)}
        </div>
        {report ? (
          <div className="rounded-xl border border-[var(--admin-border)] p-3 text-sm">
            <strong>匯入時檢查：</strong>{report.checked ? (report.problems.length ? "有問題" : "通過依賴與節點信任檢查") : "Runtime 離線，尚未檢查"}
            {report.problems.map((p, i) => <div key={i} className="text-[#aa3d37]" data-no-convert>{p.code}：{p.message}</div>)}
          </div>
        ) : null}
        {detail.status === "PENDING_REVIEW" ? (
          <div className="grid gap-2">
            <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="審核備註（選填）" aria-label="審核備註" maxLength={500} />
            <p className="text-xs text-[var(--admin-muted)]">核准會在 ComfyUI 在線時重新做依賴與節點信任檢查；離線時無法核准。</p>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" disabled={busy} onClick={() => void run(() => workflowsApi.reject(detail.workflow_id, detail.version, note), "已拒絕")}>拒絕</Button>
              <Button disabled={busy} onClick={() => void run(() => workflowsApi.approve(detail.workflow_id, detail.version, note, true), "已核准並啟用")}>核准並啟用</Button>
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

/** Workflow 管理頁：版本清單（伺服器端分頁）、審核、啟用／停用、匯入。舊版本永遠保留。 */
export function WorkflowsPage() {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [data, setData] = useState<WorkflowList | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [importing, setImporting] = useState(false);
  const [selected, setSelected] = useState<WorkflowVersion | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try { setData(await workflowsApi.list(page, pageSize)); } catch (err) { setError(err instanceof Error ? err.message : "載入失敗"); } finally { setLoading(false); }
  }, [page, pageSize]);
  useEffect(() => { void load(); }, [load]);

  const toggle = async (item: WorkflowVersion, enabled: boolean) => {
    try { await workflowsApi.setEnabled(item.workflow_id, item.version, enabled); toast.success(enabled ? "已啟用" : "已停用（已鎖定此版本的任務仍可重試）"); void load(); }
    catch (err) { toast.error(err instanceof Error ? err.message : "操作失敗"); }
  };

  const row = (item: WorkflowVersion) => (
    <div key={item.key} className="flex flex-wrap items-center gap-2 rounded-xl border border-[var(--admin-border)] p-3 text-sm">
      <button type="button" className="font-semibold underline-offset-2 hover:underline" onClick={() => setSelected(item)} data-no-convert>{item.key}</button>
      <span>{item.name}</span>
      <Badge variant={STATUS[item.status]?.variant ?? "secondary"}>{STATUS[item.status]?.label ?? item.status}</Badge>
      <Badge variant="secondary">{TASK_CATEGORIES.find((c) => c.value === item.task_category)?.label ?? item.task_category}</Badge>
      <span className="text-xs text-[var(--admin-muted)]" data-no-convert>{item.served_model_ids?.join(", ")}</span>
      <span className="ml-auto flex items-center gap-2">
        {item.status === "APPROVED" ? (<><span className="text-xs">{item.enabled ? "啟用中" : "已停用"}</span>
          <Switch checked={item.enabled} aria-label={`${item.enabled ? "停用" : "啟用"} ${item.key}`} onCheckedChange={(v) => void toggle(item, v)} /></>) : null}
        <Button size="sm" variant="secondary" onClick={() => setSelected(item)}>{item.status === "PENDING_REVIEW" ? "審核" : "詳情"}</Button>
      </span>
    </div>
  );

  return (
    <div className="grid gap-5">
      <PageHeader title="Workflow 管理" description="匯入 ComfyUI Workflow、設定錨點映射並審核。版本一經建立不可修改，舊版本永遠保留；任務建立時會鎖定當下的版本。"
        actions={<><Button variant="secondary" onClick={() => void load()}><RefreshCw className="size-4" />重新整理</Button><Button onClick={() => setImporting(true)}><Plus className="size-4" />匯入 Workflow</Button></>} />
      {error ? <p className="text-sm text-[#aa3d37]" role="alert">{error}</p> : null}
      {loading && !data ? <div className="flex items-center gap-2 text-sm"><Loader2 className="size-4 animate-spin" />載入中…</div> : null}
      {data ? (
        <>
          <PageSection title="管理員匯入" description="待審核的版本在核准並啟用前，不會被任何任務選用。">
            {data.imported.length === 0 ? <EmptyState title="尚未匯入 Workflow" description="按「匯入 Workflow」上傳 API JSON 或 UI JSON" /> : (
              <div className="grid gap-2">{data.imported.map(row)}</div>
            )}
            <PaginationBar page={page} pageSize={pageSize} total={data.meta.total} onPageChange={setPage} onPageSizeChange={(size) => { setPageSize(size); setPage(1); }} />
          </PageSection>
          <PageSection title="內建 Template" description="隨程式提供，不可修改或停用。">
            <div className="grid gap-2">{data.builtin.map(row)}</div>
          </PageSection>
        </>
      ) : null}
      {importing ? <WorkflowImportDialog onOpenChange={setImporting} onImported={() => void load()} /> : null}
      {selected ? <VersionDialog item={selected} onClose={() => setSelected(null)} onChanged={() => void load()} /> : null}
    </div>
  );
}
