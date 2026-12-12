import { syncSummary } from "@/lib/packSync";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Download, Loader2, Plus, RefreshCw, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { enginesApi, type EngineProfile, type EnginesOverview } from "@/api/engines";
import { PageSection } from "@/components/admin/PageSection";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EmptyState, PageHeader } from "@/components/ui/page";
import { Select } from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { engineStateInfo, profileDisplayState } from "@/lib/engineStatus";
import { cn } from "@/lib/utils";
import { ComputeSourceCard } from "./ComputeSourceCard";
import { EngineRuntimePanel } from "./EngineRuntimePanel";
import { ProfileEditor } from "./ProfileEditor";

/** 新增本機模型設定檔的對話框：選 Manifest 後由後端依 Manifest 產生欄位。 */
function CreateProfileDialog({ overview, open, onOpenChange, onCreated }: {
  overview: EnginesOverview; open: boolean; onOpenChange: (open: boolean) => void; onCreated: (profile: EngineProfile) => void;
}) {
  const [manifestKey, setManifestKey] = useState(overview.manifests[0]?.key ?? "");
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);
  const manifest = overview.manifests.find((m) => m.key === manifestKey);
  const create = async () => {
    if (!manifest) return;
    setSaving(true);
    try {
      const created = await enginesApi.createProfile({ manifest_id: manifest.manifest_id, manifest_version: manifest.manifest_version, name: name.trim() || undefined });
      toast.success("已建立模型設定檔");
      onCreated(created);
      onOpenChange(false);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "建立失敗");
    } finally {
      setSaving(false);
    }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>新增本機模型設定</DialogTitle>
          <DialogDescription>選擇模型的 Manifest，系統會依 Manifest 顯示需要的元件欄位。</DialogDescription>
        </DialogHeader>
        <div className="grid gap-1.5">
          <Label>模型 Manifest</Label>
          <Select value={manifestKey} onChange={(event) => setManifestKey(event.target.value)}>
            {overview.manifests.map((m) => <option key={m.key} value={m.key}>{m.model_name}（{m.key}）</option>)}
          </Select>
          {manifest && !manifest.compatibility.compatible ? (
            <p className="text-xs text-[#8e621d]">{manifest.compatibility.problems.map((p) => p.message).join("；")}（仍可設定與驗證路徑）</p>
          ) : null}
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="new-profile-name">設定名稱（選填）</Label>
          <Input id="new-profile-name" value={name} onChange={(event) => setName(event.target.value)} placeholder={manifest?.model_name} />
        </div>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={() => onOpenChange(false)}>取消</Button>
          <Button disabled={!manifest || saving} onClick={() => void create()}>{saving ? <Loader2 className="h-4 w-4 animate-spin" /> : null}建立</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** 模型管理首頁：影片／圖片模型、雲端 Provider、引擎狀態、路徑與依賴、連線與推論測試。 */
export function ModelManagementPage() {
  /* overview 後端總覽；loading／error 三態；selectedId 選中的設定檔；createOpen 新增對話框；importing 匯入中 */
  const [overview, setOverview] = useState<EnginesOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [syncMessage, setSyncMessage] = useState("");
  const [importing, setImporting] = useState(false);

  const load = useCallback(async () => {
    setError(null);
    try {
      const data = await enginesApi.overview();
      setOverview(data);
      setSelectedId((current) => current && data.profiles.some((p) => p.id === current) ? current : data.profiles[0]?.id ?? null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "讀取模型管理資料失敗");
    } finally {
      setLoading(false);
    }
  }, []);

  async function syncPacks() {
    if (syncing) return;
    setSyncing(true);
    setSyncMessage("同步中，大型模型可能需要較長時間。");
    try {
      const result = await enginesApi.syncPacks();
      setSyncMessage(syncSummary(result));
      if (result.packs) await load();
    } catch (error) {
      setSyncMessage(`未能確認同步結果，請查看服務紀錄。 ${error instanceof Error ? error.message : ""}`);
    } finally {
      setSyncing(false);
    }
  }

  useEffect(() => { void load(); }, [load]);

  const selected = overview?.profiles.find((p) => p.id === selectedId) ?? null;
  const selectedManifest = useMemo(() => overview?.manifests.find((m) => selected && m.manifest_id === selected.manifest_id && m.manifest_version === selected.manifest_version) ?? null, [overview, selected]);

  const importController = async () => {
    setImporting(true);
    try {
      const result = await enginesApi.importController();
      toast.success(result.imported.length ? `已匯入 ${result.imported.length} 個設定檔` : "沒有新的設定需要匯入（相同路徑已存在）");
      await load();
      if (result.imported[0]) setSelectedId(result.imported[0].id);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "匯入失敗");
    } finally {
      setImporting(false);
    }
  };

  const remove = async (profile: EngineProfile) => {
    if (!window.confirm(`確定刪除「${profile.name}」？修訂歷史會保留，但設定檔將無法再選用。`)) return;
    try {
      await enginesApi.deleteProfile(profile.id);
      toast.success("已刪除");
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "刪除失敗");
    }
  };

  if (loading) return <div className="flex items-center gap-2 p-8 text-sm text-[var(--admin-muted)]"><Loader2 className="h-4 w-4 animate-spin" />讀取中…</div>;
  if (error || !overview) {
    return (
      <div className="grid gap-3 p-8">
        <p className="text-sm text-[#aa3d37]">{error ?? "讀取失敗"}</p>
        <div><Button variant="secondary" onClick={() => { setLoading(true); void load(); }}><RefreshCw className="h-4 w-4" />重試</Button></div>
      </div>
    );
  }

  const ctrl = overview.controller;
  const gpu = ctrl.gpu;
  const residency = ctrl.status;
  return (
    <div className="grid gap-6">
      <PageHeader title="模型管理" description="本機模型與雲端 API 並存：影片與圖片可各自選擇運算來源；新模型以 Manifest 與 Adapter 接入，不需改寫核心。"
        actions={<Button variant="secondary" onClick={() => void load()}><RefreshCw className="h-4 w-4" />重新整理</Button>} />

      <PageSection title="模型包同步" description="只下載管理員清單核准的檔案，可能佔用大量磁碟空間。安裝後仍需確認引擎相容性。">
        <Button variant="secondary" disabled={syncing} onClick={() => void syncPacks()}>
          {syncing ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}同步核准模型包
        </Button>
        <p role="status" className="break-words text-sm">{syncMessage}</p>
      </PageSection>

      <PageSection title="運算來源" description="影片與圖片分別限制可用模型與派發來源；本機離線不會切換雲端。文字模型依系統設定的有效文字 Provider，清單由唯讀查詢同步。">
        <div className="grid gap-4 lg:grid-cols-2">
          {(["video", "image"] as const).map((capability) => (
            <ComputeSourceCard key={capability} capability={capability} selection={overview.selection[capability]}
              defaultModel={capability === "video" ? overview.default_models.video_model : overview.default_models.image_model}
              profiles={overview.profiles} cloudModels={overview.cloud.models[capability]} onChanged={() => void load()} />
          ))}
        </div>
      </PageSection>

      <PageSection title="引擎運行狀態" description="D．Engine Controller 與 GPU 狀態。Controller 正常不代表模型已載入，請以下方「測試連線」分項確認。">
        <div className="flex flex-wrap gap-2 text-sm">
          <Badge variant={ctrl.configured ? (ctrl.reachable ? "success" : "destructive") : "warning"}>
            Controller：{!ctrl.configured ? "未設定" : ctrl.reachable ? "可連線" : "無法連線"}
          </Badge>
          {ctrl.configured ? <Badge variant={ctrl.authorized ? "success" : "destructive"}>Token：{ctrl.authorized ? "驗證通過" : ctrl.has_token ? "驗證失敗" : "未設定"}</Badge> : null}
          {ctrl.reachable ? <Badge variant={ctrl.supports_management ? "success" : "warning"}>管理功能：{ctrl.supports_management ? "已啟用" : "未啟用（Controller 需設定 Token）"}</Badge> : null}
          {gpu ? <Badge variant={gpu.available ? "info" : "warning"}>{gpu.available ? `${gpu.name}・${gpu.memory_used_mib}／${gpu.memory_total_mib} MiB` : "未偵測到 GPU"}</Badge> : null}
          {residency ? <Badge variant={residency.state === "LOADED" ? "success" : "secondary"}>GPU 常駐：{residency.state === "LOADED" ? `${residency.engine}（PID ${residency.pid}）` : "無"}</Badge> : null}
        </div>
        {ctrl.error ? <p className="mt-2 text-sm text-[#aa3d37]">{ctrl.error}</p> : null}
        {!ctrl.configured ? <p className="mt-2 text-sm text-[var(--admin-muted)]">請在後端設定 FILMPRINT_ENGINE_HOOK_URL 與 FILMPRINT_ENGINE_HOOK_TOKEN，並以相同 Token 啟動 scripts/local_engine_controller.py。</p> : null}
      </PageSection>

      <PageSection title="本機模型設定" description="E．模型路徑及依賴管理／F．模型連線與推論測試。同一個模型可建立多份設定（例如不同量化版本），每次儲存都會保留修訂版本。"
        actions={<div className="flex gap-2">
          <Button variant="secondary" disabled={importing || !ctrl.configured} onClick={() => void importController()}>
            {importing ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}從 Controller 匯入
          </Button>
          <Button onClick={() => setCreateOpen(true)}><Plus className="h-4 w-4" />新增設定</Button>
        </div>}>
        {overview.profiles.length === 0 ? (
          <EmptyState title="尚未建立本機模型設定" description="可從 Engine Controller 匯入現有設定（保留既有路徑），或依 Manifest 新增。" />
        ) : (
          <div className="grid gap-4 lg:grid-cols-[280px_minmax(0,1fr)]">
            <ul className="grid content-start gap-2">
              {overview.profiles.map((profile) => {
                const info = engineStateInfo(profileDisplayState(profile));
                return (
                  <li key={profile.id}>
                    <button type="button" onClick={() => setSelectedId(profile.id)}
                      className={cn("grid w-full gap-1 rounded-xl border p-3 text-left", profile.id === selectedId ? "border-[var(--admin-forest)] bg-[var(--admin-accent-soft)]" : "border-[var(--admin-border)] hover:bg-[#f8faf6]")}>
                      <span className="text-sm font-semibold">{profile.name}</span>
                      <span className="flex flex-wrap gap-1">
                        <Badge variant="secondary">{profile.capability === "image" ? "圖片" : "影片"}</Badge>
                        <Badge variant={info.tone}>{info.label}</Badge>
                        {profile.active_for?.length ? <Badge variant="success">使用中</Badge> : null}
                      </span>
                      <span className="text-xs text-[var(--admin-muted)]" data-no-convert>{profile.manifest_id}@{profile.manifest_version}・rev {profile.revision}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
            {selected && selectedManifest ? (
              <div className="grid gap-4">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-base font-semibold">{selected.name}</h3>
                  <Badge variant="outline">{selectedManifest.model_name}</Badge>
                  <Badge variant="secondary" data-no-convert>{selectedManifest.adapter_id}</Badge>
                  {selectedManifest.quantization ? <Badge variant="secondary">{selectedManifest.quantization}</Badge> : null}
                  {selectedManifest.hardware.min_vram_gb ? <Badge variant="secondary">VRAM ≥ {selectedManifest.hardware.min_vram_gb} GB</Badge> : null}
                  <Button variant="ghost" size="sm" className="ml-auto" onClick={() => void remove(selected)}><Trash2 className="h-4 w-4" />刪除</Button>
                </div>
                {selected.compatibility && !selected.compatibility.compatible ? (
                  <p className="rounded-xl border border-[#eddfc4] bg-[#fcf6e9] p-3 text-sm text-[#8e621d]">
                    {selected.compatibility.problems.map((p) => p.message).join("；")}。可設定與驗證路徑，但在對應 Adapter 完成前無法啟動或推論。
                  </p>
                ) : null}
                <Tabs defaultValue="paths">
                  <TabsList>
                    <TabsTrigger value="paths">路徑與依賴</TabsTrigger>
                    <TabsTrigger value="runtime">運行與測試</TabsTrigger>
                  </TabsList>
                  <TabsContent value="paths" className="pt-4">
                    <ProfileEditor profile={selected} manifest={selectedManifest} onSaved={() => void load()} />
                  </TabsContent>
                  <TabsContent value="runtime" className="pt-4">
                    <EngineRuntimePanel key={selected.id} profile={selected} manifest={selectedManifest} onChanged={() => void load()} />
                  </TabsContent>
                </Tabs>
              </div>
            ) : selected ? <p className="text-sm text-[#aa3d37]">找不到此設定的 Manifest（{selected.manifest_id}@{selected.manifest_version}），設定內容仍保留。</p> : null}
          </div>
        )}
      </PageSection>

      <PageSection title="雲端 API Provider" description="C．既有雲端 Provider 完整保留；API Key 與 Base URL 請在「系統設定 → 模型」管理，此處只顯示是否已設定，不會顯示密鑰。"
        actions={<Button asChild variant="secondary"><Link to="/settings">前往系統設定</Link></Button>}>
        {overview.cloud.channels.length === 0 ? <EmptyState title="尚未設定雲端渠道" description="可在系統設定新增 TokenFree 或 OpenAI 相容渠道" /> : (
          <div className="grid gap-2">
            {overview.cloud.channels.map((ch) => (
              <div key={ch.id} className="flex flex-wrap items-center gap-2 rounded-xl border border-[var(--admin-border)] p-3 text-sm">
                <span className="font-semibold">{ch.name}</span>
                <Badge variant="secondary" data-no-convert>{ch.id}</Badge>
                <Badge variant={ch.enabled ? "success" : "secondary"}>{ch.enabled ? "啟用" : "停用"}</Badge>
                <Badge variant={ch.has_api_key ? "success" : "warning"}>{ch.has_api_key ? "API Key 已設定" : "未設定 API Key"}</Badge>
                <span className="text-xs text-[var(--admin-muted)]" data-no-convert>{ch.base_url}</span>
                <span className="text-xs text-[var(--admin-muted)]">{ch.model_count} 個模型</span>
              </div>
            ))}
          </div>
        )}
      </PageSection>

      <PageSection title="引擎架構總覽" description="Model Manifest、Engine Adapter 與 Runtime Driver。新增 H4／H5 時：相容既有 Runtime 只需新增 Manifest；協定不同才需新增 Adapter。">
        <div className="grid gap-4 lg:grid-cols-3">
          <div className="grid content-start gap-2">
            <h4 className="text-sm font-semibold">Model Manifest</h4>
            {overview.manifests.map((m) => (
              <div key={m.key} className="rounded-xl border border-[var(--admin-border)] p-3 text-sm">
                <div className="font-semibold">{m.model_name}</div>
                <div className="text-xs text-[var(--admin-muted)]" data-no-convert>{m.key}・{m.engine_id}/{m.engine_version}・{m.runtime.kind}</div>
                <div className="mt-1 flex flex-wrap gap-1">
                  <Badge variant={m.compatibility.compatible ? "success" : "warning"}>{m.compatibility.compatible ? "可執行" : "尚無 Adapter／Runtime"}</Badge>
                  <Badge variant="secondary">{m.capability === "video" ? "影片" : "圖片"}</Badge>
                  <Badge variant="secondary">{m.components.length} 個元件</Badge>
                </div>
              </div>
            ))}
            {overview.manifest_issues.map((issue) => <p key={issue.source} className="text-xs text-[#aa3d37]">{issue.source}：{issue.error}</p>)}
          </div>
          <div className="grid content-start gap-2">
            <h4 className="text-sm font-semibold">Engine Adapter</h4>
            {overview.adapters.map((a) => (
              <div key={a.adapter_id} className="rounded-xl border border-[var(--admin-border)] p-3 text-sm">
                <div className="font-semibold">{a.label}</div>
                <div className="text-xs text-[var(--admin-muted)]" data-no-convert>{a.adapter_id}・{a.runtime_kinds.join(", ")}・{a.api_protocols.join(", ")}</div>
              </div>
            ))}
          </div>
          <div className="grid content-start gap-2">
            <h4 className="text-sm font-semibold">Runtime Driver</h4>
            {overview.runtimes.map((r) => (
              <div key={r.kind} className="flex items-center justify-between gap-2 rounded-xl border border-[var(--admin-border)] p-3 text-sm">
                <span>{r.label}</span>
                <Badge variant={r.implemented ? "success" : "secondary"}>{r.implemented ? "已實作" : "尚未實作"}</Badge>
              </div>
            ))}
          </div>
        </div>
      </PageSection>

      {createOpen ? <CreateProfileDialog overview={overview} open onOpenChange={setCreateOpen}
        onCreated={(profile) => { setSelectedId(profile.id); void load(); }} /> : null}
    </div>
  );
}
