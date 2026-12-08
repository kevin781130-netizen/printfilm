import { useEffect, useMemo, useState } from "react";
import { FolderOpen, Loader2, RotateCcw, Save, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import { enginesApi, type EngineManifest, type EngineProfile, type EngineReport } from "@/api/engines";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { COMPONENT_STATUS, checkInfo, componentPathsFor, formatBytes } from "@/lib/engineStatus";
import { FileBrowserDialog } from "./FileBrowserDialog";

type Props = {
  profile: EngineProfile;
  manifest: EngineManifest;
  onSaved: (profile: EngineProfile) => void;
};

type BrowseTarget = { key: string; kind: "file" | "dir"; title: string; extensions: string[]; value: string };

/** 由 Profile 建立可編輯草稿（元件欄位依 Manifest 動態產生）。 */
function draftFrom(profile: EngineProfile, manifest: EngineManifest) {
  return {
    name: profile.name,
    component_paths: componentPathsFor(manifest.components, profile.component_paths),
    options: Object.fromEntries(manifest.options.map((o) => [o.id, profile.options[o.id] ?? o.default])),
    runtime: { ...profile.runtime, extra_args: profile.runtime.extra_args ?? [] },
  };
}

/**
 * 模型路徑與依賴管理：欄位完全由 Manifest 決定（H3 的 Diffusion／LLM／VAE 不寫死在通用設定）。
 * 儲存會帶 expected_revision 避免覆蓋他人修改；驗證由 Engine Controller 檢查實際檔案。
 */
export function ProfileEditor({ profile, manifest, onSaved }: Props) {
  /* draft 編輯中的設定；saving／validating 動作狀態；report 最近一次驗證結果；browse 開啟中的選擇器 */
  const [draft, setDraft] = useState(() => draftFrom(profile, manifest));
  const [saving, setSaving] = useState(false);
  const [validating, setValidating] = useState(false);
  const [report, setReport] = useState<EngineReport | null>(null);
  const [browse, setBrowse] = useState<BrowseTarget | null>(null);

  useEffect(() => {
    setDraft(draftFrom(profile, manifest));
    setReport(null);
  }, [profile, manifest]);

  const fileResults = useMemo(() => {
    const map: Record<string, { status: string; message: string; format?: unknown; size?: unknown }> = {};
    for (const item of report?.items ?? []) {
      if (item.id.startsWith("file:")) {
        map[item.id.slice(5)] = { status: String(item.detail?.status ?? item.status), message: item.message, format: item.detail?.format, size: item.detail?.size_bytes };
      }
    }
    return map;
  }, [report]);

  const dirty = JSON.stringify(draft) !== JSON.stringify(draftFrom(profile, manifest));

  const save = async () => {
    setSaving(true);
    try {
      const saved = await enginesApi.updateProfile(profile.id, { ...draft, expected_revision: profile.revision });
      toast.success(`已儲存（第 ${saved.revision} 版）`);
      onSaved(saved);
      return saved;
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "儲存失敗");
      return null;
    } finally {
      setSaving(false);
    }
  };

  const validate = async () => {
    if (dirty && !(await save())) return;
    setValidating(true);
    setReport(null);
    try {
      const result = await enginesApi.validate(profile.id);
      setReport(result);
      if (result.ok) toast.success("路徑與配置驗證通過");
      else toast.error("驗證未通過，請查看各欄位結果");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "驗證失敗");
    } finally {
      setValidating(false);
    }
  };

  const pathRow = (key: string, label: string, kind: "file" | "dir", required: boolean, extensions: string[], value: string,
    onChange: (next: string) => void, hint?: string) => {
    const result = fileResults[key];
    const tone = result ? (result.status === "OK" ? "success" : result.status === "NOT_SET" && !required ? "secondary" : "destructive") : null;
    return (
      <div key={key} className="grid gap-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <Label htmlFor={`path-${key}`}>{label}</Label>
          {required ? <Badge variant="outline">必要</Badge> : <Badge variant="secondary">選填</Badge>}
          <Badge variant="secondary">{kind === "dir" ? "資料夾" : extensions.length ? extensions.join("／") : "檔案"}</Badge>
          {result && tone ? (
            <Badge variant={tone}>{COMPONENT_STATUS[result.status] ?? result.status}
              {result.format ? `・${String(result.format)}` : ""}{typeof result.size === "number" ? `・${formatBytes(result.size)}` : ""}</Badge>
          ) : null}
        </div>
        <div className="flex gap-2">
          <Input id={`path-${key}`} value={value} onChange={(event) => onChange(event.target.value)} placeholder={kind === "dir" ? "例如 E:\\models\\loras" : "例如 E:\\models\\model.gguf"} data-no-convert spellCheck={false} />
          <Button variant="secondary" onClick={() => setBrowse({ key, kind, title: `選擇${label}`, extensions, value })}>
            <FolderOpen className="h-4 w-4" />{kind === "dir" ? "選擇資料夾" : "選擇檔案"}
          </Button>
        </div>
        {result && result.status !== "OK" && result.message ? <p className="text-xs text-[#aa3d37]">{result.message}</p> : hint ? <p className="text-xs text-[var(--admin-muted)]">{hint}</p> : null}
      </div>
    );
  };

  const setPath = (key: string, next: string) => setDraft((d) => ({ ...d, component_paths: { ...d.component_paths, [key]: next } }));
  const setRuntime = (patch: Partial<typeof draft.runtime>) => setDraft((d) => ({ ...d, runtime: { ...d.runtime, ...patch } }));
  const setOption = (key: string, next: unknown) => setDraft((d) => ({ ...d, options: { ...d.options, [key]: next } }));

  return (
    <div className="grid gap-6">
      <div className="grid gap-4 md:grid-cols-2">
        <div className="grid gap-1.5">
          <Label htmlFor="profile-name">設定名稱</Label>
          <Input id="profile-name" value={draft.name} onChange={(event) => setDraft((d) => ({ ...d, name: event.target.value }))} />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="profile-port">Runtime 連接埠（僅 127.0.0.1）</Label>
          <Input id="profile-port" type="number" min={1024} max={65535} value={draft.runtime.port ?? ""}
            onChange={(event) => setRuntime({ port: event.target.value ? Number(event.target.value) : null })} />
        </div>
      </div>

      <div className="grid gap-4">
        <h4 className="text-sm font-semibold">Runtime（{manifest.runtime.kind}）</h4>
        {pathRow("executable", "Runtime 執行檔", "file", true, [], draft.runtime.executable, (v) => setRuntime({ executable: v }),
          manifest.runtime.executable_hint ? `需求：${manifest.runtime.executable_hint}${manifest.runtime.min_version ? `（${manifest.runtime.min_version}）` : ""}` : undefined)}
        {pathRow("working_dir", "工作目錄", "dir", false, [], draft.runtime.working_dir, (v) => setRuntime({ working_dir: v }))}
      </div>

      <div className="grid gap-4">
        <h4 className="text-sm font-semibold">模型元件（依 Manifest {manifest.manifest_id}@{manifest.manifest_version}）</h4>
        {manifest.components.map((component) => pathRow(component.id, component.label, component.kind, component.required,
          component.extensions, draft.component_paths[component.id] ?? "", (v) => setPath(component.id, v), component.description))}
      </div>

      {manifest.options.length ? (
        <div className="grid gap-4">
          <h4 className="text-sm font-semibold">Runtime 選項</h4>
          {manifest.options.map((option) => (
            <div key={option.id} className="grid gap-1.5">
              <Label htmlFor={`opt-${option.id}`}>{option.label}</Label>
              {option.type === "bool" ? (
                <Switch id={`opt-${option.id}`} checked={Boolean(draft.options[option.id])} onCheckedChange={(checked) => setOption(option.id, checked)} />
              ) : option.type === "enum" ? (
                <Select id={`opt-${option.id}`} value={String(draft.options[option.id] ?? "")} onChange={(event) => setOption(option.id, event.target.value)}>
                  {option.choices.map((choice) => <option key={choice} value={choice}>{choice}</option>)}
                </Select>
              ) : (
                <Input id={`opt-${option.id}`} type={option.type === "string" ? "text" : "number"} value={String(draft.options[option.id] ?? "")}
                  onChange={(event) => setOption(option.id, option.type === "string" ? event.target.value : event.target.value === "" ? null : Number(event.target.value))} />
              )}
              {option.description ? <p className="text-xs text-[var(--admin-muted)]">{option.description}</p> : null}
            </div>
          ))}
          <div className="grid gap-1.5">
            <Label htmlFor="extra-args">額外參數（以空白分隔，不可含路徑）</Label>
            <Input id="extra-args" value={draft.runtime.extra_args.join(" ")} data-no-convert spellCheck={false}
              onChange={(event) => setRuntime({ extra_args: event.target.value.split(/\s+/).filter(Boolean) })} />
          </div>
        </div>
      ) : null}

      {report ? (
        <div className="grid gap-2 rounded-xl border border-[var(--admin-border)] p-4">
          <div className="text-sm font-semibold">驗證結果</div>
          {report.items.filter((item) => !item.id.startsWith("file:")).map((item) => (
            <div key={item.id} className="flex items-start gap-2 text-sm">
              <Badge variant={checkInfo(item.status).tone}>{checkInfo(item.status).label}</Badge>
              <span className="font-medium">{item.label}</span>
              <span className="text-[var(--admin-muted)]">{item.message}</span>
            </div>
          ))}
        </div>
      ) : null}

      <div className="flex flex-wrap gap-2">
        <Button onClick={() => void save()} disabled={saving || !dirty}>
          {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}儲存設定
        </Button>
        <Button variant="secondary" onClick={() => void validate()} disabled={validating || saving}>
          {validating ? <Loader2 className="h-4 w-4 animate-spin" /> : <ShieldCheck className="h-4 w-4" />}{validating ? "路徑驗證中…" : "驗證路徑與配置"}
        </Button>
        <Button variant="ghost" onClick={() => setDraft(draftFrom(profile, manifest))} disabled={!dirty}>
          <RotateCcw className="h-4 w-4" />放棄修改
        </Button>
        <span className="self-center text-xs text-[var(--admin-muted)]">第 {profile.revision} 版{dirty ? "・有未儲存的修改" : ""}</span>
      </div>

      {browse ? (
        <FileBrowserDialog open onOpenChange={(open) => !open && setBrowse(null)} kind={browse.kind} title={browse.title}
          extensions={browse.extensions} initialPath={browse.value}
          onSelect={(value) => {
            if (browse.key === "executable") setRuntime({ executable: value });
            else if (browse.key === "working_dir") setRuntime({ working_dir: value });
            else setPath(browse.key, value);
          }} />
      ) : null}
    </div>
  );
}
