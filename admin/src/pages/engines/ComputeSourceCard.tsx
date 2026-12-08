import { useEffect, useState } from "react";
import { Cloud, Cpu, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { enginesApi, type ComputeSelection, type EngineProfile } from "@/api/engines";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { cn } from "@/lib/utils";
import { sourceLabel } from "@/lib/engineStatus";

type Props = {
  capability: "video" | "image";
  selection: ComputeSelection;
  defaultModel: string;
  profiles: EngineProfile[];
  cloudModels: { id: string; name: string }[];
  onChanged: () => void;
};

/**
 * 影片或圖片的運算來源（各自獨立）：本機模型設定檔或雲端 API 模型。
 * 套用後後端會切換預設模型，任務系統即依此路由；雲端渠道設定不會被修改。
 */
export function ComputeSourceCard({ capability, selection, defaultModel, profiles, cloudModels, onChanged }: Props) {
  /* source／profileId／cloudModel 表單值；saving 套用中 */
  const [source, setSource] = useState(selection.source);
  const [profileId, setProfileId] = useState(selection.profile_id ?? "");
  const [cloudModel, setCloudModel] = useState(selection.source === "cloud" ? defaultModel : selection.cloud_model_id);
  const [saving, setSaving] = useState(false);
  const title = capability === "video" ? "影片運算" : "圖片運算";
  const localProfiles = profiles.filter((p) => p.capability === capability);
  const runnable = localProfiles.filter((p) => p.compatibility?.compatible !== false);

  useEffect(() => {
    setSource(selection.source);
    setProfileId(selection.profile_id ?? runnable[0]?.id ?? "");
    setCloudModel(selection.source === "cloud" ? defaultModel : selection.cloud_model_id);
    // runnable 由 profiles 推得，避免每次 render 重設
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selection, defaultModel]);

  const apply = async () => {
    setSaving(true);
    try {
      const result = await enginesApi.setComputeSource(capability, source === "local"
        ? { source, profile_id: profileId }
        : { source, cloud_model_id: cloudModel || null });
      toast.success(`${title}已切換為${sourceLabel(result.source)}（預設模型：${result.default_model || "無"}）`);
      onChanged();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "切換失敗");
    } finally {
      setSaving(false);
    }
  };

  const option = (value: "local" | "cloud", Icon: typeof Cpu, label: string, hint: string) => (
    <button type="button" onClick={() => setSource(value)} aria-pressed={source === value}
      className={cn("flex flex-1 items-start gap-3 rounded-xl border p-3 text-left transition-colors",
        source === value ? "border-[var(--admin-forest)] bg-[var(--admin-accent-soft)]" : "border-[var(--admin-border)] hover:bg-[#f8faf6]")}>
      <Icon className="mt-0.5 h-4 w-4 shrink-0" />
      <span><span className="block text-sm font-semibold">{label}</span><span className="block text-xs text-[var(--admin-muted)]">{hint}</span></span>
    </button>
  );

  return (
    <div className="grid gap-3 rounded-2xl border border-[var(--admin-border)] p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h4 className="text-sm font-semibold">{title}</h4>
        <Badge variant={selection.source === "local" ? "success" : "info"}>目前：{sourceLabel(selection.source)}</Badge>
        <span className="min-w-0 truncate text-xs text-[var(--admin-muted)]" data-no-convert>預設模型 {defaultModel || "（無）"}</span>
      </div>
      <div className="flex flex-col gap-2 sm:flex-row">
        {option("local", Cpu, "本機模型", "使用本機 GPU 與模型設定檔")}
        {option("cloud", Cloud, "雲端 API", "使用既有雲端 Provider 與模型")}
      </div>
      {source === "local" ? (
        runnable.length ? (
          <Select value={profileId} onChange={(event) => setProfileId(event.target.value)} aria-label={`${title}本機模型設定`}>
            {runnable.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </Select>
        ) : (
          <p className="text-sm text-[#8e621d]">
            {localProfiles.length ? "已建立的設定檔都還沒有可執行的 Adapter／Runtime，暫時無法使用本機推論。" : "尚未建立此種類的本機模型設定檔。"}
          </p>
        )
      ) : cloudModels.length ? (
        <Select value={cloudModel} onChange={(event) => setCloudModel(event.target.value)} aria-label={`${title}雲端模型`}>
          {cloudModels.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
        </Select>
      ) : (
        <p className="text-sm text-[#8e621d]">尚無可用的雲端模型，請先於「系統設定 → 模型」設定 API Key。</p>
      )}
      <div>
        <Button size="sm" disabled={saving || (source === "local" && !runnable.length) || (source === "cloud" && !cloudModels.length)} onClick={() => void apply()}>
          {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : null}套用{title}來源
        </Button>
      </div>
    </div>
  );
}
