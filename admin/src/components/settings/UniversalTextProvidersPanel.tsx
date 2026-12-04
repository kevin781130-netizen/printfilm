import { useCallback, useEffect, useState } from "react";
import { Plus, RefreshCw, Save } from "lucide-react";
import { toast } from "sonner";
import { Switch } from "@/components/ui/switch";
import { api, type AdminRoutingChannel, type AdminRoutingSettings } from "@/api/client";

type DiscoveryModel = { id: string; label: string; capability: string; verification?: string };
type Draft = { id: string; name: string; base_url: string; api_key: string };
type Props = { onSaved?: () => void };

const EMPTY_DRAFT: Draft = { id: "", name: "", base_url: "", api_key: "" };
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);

function isLoopbackHttp(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === "http:" && LOOPBACK_HOSTS.has(url.hostname);
  } catch {
    return false;
  }
}

function asTextProvider(channel: AdminRoutingChannel): boolean {
  return channel.advanced_config?.supported_capabilities?.includes("text") ?? false;
}

export function UniversalTextProvidersPanel({ onSaved }: Props) {
  const [channels, setChannels] = useState<AdminRoutingChannel[]>([]);
  const [keys, setKeys] = useState<Record<string, string>>({});
  const [clearKeys, setClearKeys] = useState<Record<string, boolean>>({});
  const [savedIds, setSavedIds] = useState<string[]>([]);
  const [existingIds, setExistingIds] = useState<string[]>([]);
  const [dirtyIds, setDirtyIds] = useState<Record<string, boolean>>({});
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [discovered, setDiscovered] = useState<Record<string, DiscoveryModel[]>>({});
  const [selected, setSelected] = useState<Record<string, string[]>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const result = await api<AdminRoutingSettings>("/api/admin/settings/routing");
      const providers = result.system_channels.filter(asTextProvider);
      setChannels(providers);
      setExistingIds(result.system_channels.map((channel) => channel.id));
      setSavedIds(providers.map((channel) => channel.id));
      setDirtyIds({});
      setKeys({});
      setClearKeys({});
      setDiscovered({});
      setSelected({});
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "載入文字模型渠道失敗");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  function markDirty(id: string) {
    setDirtyIds((current) => ({ ...current, [id]: true }));
  }

  function updateChannel(id: string, patch: Partial<AdminRoutingChannel>) {
    setChannels((current) => current.map((item) => item.id === id ? { ...item, ...patch } : item));
    markDirty(id);
  }

  function addProvider() {
    const id = draft.id.trim().toLowerCase();
    const name = draft.name.trim();
    const baseUrl = draft.base_url.trim().replace(/\/$/, "");
    const apiKey = draft.api_key.trim();
    if (!/^[a-z0-9][a-z0-9_-]{1,63}$/.test(id) || id === "tokenfree" ||
        id === "universal-local-text" || id === "universal-cloud-text") {
      toast.error("渠道 ID 需為 2–64 位小寫英數字、底線或連字號");
      return;
    }
    if (!name || !baseUrl || existingIds.includes(id) || channels.some((channel) => channel.id === id)) {
      toast.error("請填寫名稱、Base URL，且渠道 ID 不可重複");
      return;
    }
    if (!isLoopbackHttp(baseUrl) && !apiKey) {
      toast.error("雲端 HTTPS 渠道必須提供自己的 API Key");
      return;
    }
    const channel: AdminRoutingChannel = {
      id, name, base_url: baseUrl, api_key: "", has_api_key: false,
      api_format: "openai", protocol: "openai", models: [], enabled: true,
      sort_order: channels.length + 10,
      advanced_config: { protocol: "openai", supported_capabilities: ["text"], model_capabilities: {} },
    };
    setChannels((current) => [...current, channel]);
    setExistingIds((current) => [...current, id]);
    setDirtyIds((current) => ({ ...current, [id]: true }));
    if (apiKey) setKeys((current) => ({ ...current, [id]: apiKey }));
    setDraft(EMPTY_DRAFT);
    toast.success("渠道已加入草稿；儲存後才會生效");
  }

  async function refreshModels(channel: AdminRoutingChannel) {
    setBusyId(channel.id);
    try {
      const result = await api<{ models: DiscoveryModel[] }>("/api/admin/settings/upstream/models", {
        method: "POST",
        body: JSON.stringify({ channel_id: channel.id, capability: "text" }),
      });
      setDiscovered((current) => ({ ...current, [channel.id]: result.models }));
      setSelected((current) => ({ ...current, [channel.id]: [] }));
      toast.success(`取得 ${result.models.length} 個模型候選；尚未執行生成驗證`);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "讀取模型清單失敗");
    } finally {
      setBusyId("");
    }
  }

  function applyDiscovered(channel: AdminRoutingChannel) {
    const ids = selected[channel.id] ?? [];
    if (!ids.length) return;
    markDirty(channel.id);
    setChannels((current) => current.map((item) => {
      if (item.id !== channel.id) return item;
      const models = [...new Set([...item.models, ...ids])];
      return {
        ...item,
        models,
        advanced_config: {
          ...item.advanced_config,
          protocol: "openai",
          supported_capabilities: ["text"],
          model_capabilities: {
            ...(item.advanced_config?.model_capabilities ?? {}),
            ...Object.fromEntries(ids.map((id) => [id, "text" as const])),
          },
        },
      };
    }));
    setSelected((current) => ({ ...current, [channel.id]: [] }));
  }

  async function save() {
    if (saving) return;
    if (channels.some((channel) => clearKeys[channel.id] && channel.enabled && !isLoopbackHttp(channel.base_url))) {
      toast.error("清除雲端 API Key 前，請先停用該渠道");
      return;
    }
    setSaving(true);
    try {
      await api("/api/admin/settings/routing", {
        method: "PATCH",
        body: JSON.stringify({
          system_channels: channels.map((channel) => ({
            id: channel.id,
            name: channel.name,
            base_url: channel.base_url,
            api_key: keys[channel.id]?.trim() || undefined,
            clear_api_key: Boolean(clearKeys[channel.id]),
            api_format: "openai",
            protocol: "openai",
            models: channel.models,
            enabled: channel.enabled,
            sort_order: channel.sort_order,
            advanced_config: {
              ...channel.advanced_config,
              protocol: "openai",
              supported_capabilities: ["text"],
              model_capabilities: Object.fromEntries(channel.models.map((id) => [id, "text"])),
            },
          })),
        }),
      });
      toast.success("文字模型渠道已安全儲存");
      await load();
      onSaved?.();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "儲存渠道失敗");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="rounded-xl border border-[var(--admin-border)] bg-[var(--admin-surface)] p-4 space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold">通用文字模型渠道</h3>
          <p className="mt-1 text-xs leading-5 text-[var(--admin-muted)]">
            LM Studio 與自訂 OpenAI 相容 API 分開保存。模型名稱相同也不會共用憑證或自動切換渠道。
          </p>
        </div>
        <button type="button" className="admin-btn admin-btn-primary" onClick={() => void save()} disabled={saving || loading}>
          <Save className="mr-1.5 h-4 w-4" />{saving ? "儲存中…" : "儲存渠道"}
        </button>
      </div>

      <div className="grid gap-3 md:grid-cols-2">
        <label className="space-y-1 text-xs">
          <span>渠道 ID</span>
          <input className="settings-input" value={draft.id} placeholder="lm-studio / cloud-openai"
            onChange={(event) => setDraft((current) => ({ ...current, id: event.target.value }))} />
        </label>
        <label className="space-y-1 text-xs">
          <span>顯示名稱</span>
          <input className="settings-input" value={draft.name} placeholder="LM Studio / My API"
            onChange={(event) => setDraft((current) => ({ ...current, name: event.target.value }))} />
        </label>
        <label className="space-y-1 text-xs md:col-span-2">
          <span>OpenAI 相容 Base URL</span>
          <input className="settings-input" value={draft.base_url} placeholder="http://127.0.0.1:1234/v1 或 https://api.example.com/v1"
            onChange={(event) => setDraft((current) => ({ ...current, base_url: event.target.value }))} />
        </label>
        <label className="space-y-1 text-xs md:col-span-2">
          <span>此渠道專用 API Key（本地 loopback 可留空）</span>
          <input className="settings-input" type="password" autoComplete="new-password" value={draft.api_key}
            onChange={(event) => setDraft((current) => ({ ...current, api_key: event.target.value }))} />
        </label>
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="admin-btn admin-btn-secondary" onClick={() => setDraft({
          id: "lm-studio", name: "LM Studio", base_url: "http://127.0.0.1:1234/v1", api_key: "",
        })}>填入 LM Studio 預設值</button>
        <button type="button" className="admin-btn admin-btn-secondary" onClick={addProvider}>
          <Plus className="mr-1 h-4 w-4" />加入渠道
        </button>
      </div>

      {loading ? <p className="text-xs text-[var(--admin-muted)]">載入渠道…</p> : null}
      {!loading && channels.length === 0 ? <p className="rounded-lg bg-[var(--admin-soft)] p-3 text-xs text-[var(--admin-muted)]">尚無自訂文字渠道。加入 LM Studio 或雲端 API 即可開始。</p> : null}

      {channels.map((channel) => (
        <div key={channel.id} className="rounded-lg border border-[var(--admin-border)] p-3 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="min-w-0">
              <strong className="text-sm">{channel.name}</strong>
              <code className="ml-2 text-[10px] text-[var(--admin-muted)]">{channel.id}</code>
              <p className="mt-1 break-all text-xs text-[var(--admin-muted)]">{channel.base_url}</p>
            </div>
            <div className="flex items-center gap-2 text-xs">
              <span>{channel.enabled ? "啟用" : "停用"}</span>
              <Switch checked={channel.enabled} aria-label={`${channel.name} 啟用`}
                onCheckedChange={(enabled) => updateChannel(channel.id, { enabled })} />
            </div>
          </div>
          <div className="grid gap-2 md:grid-cols-2">
            <label className="space-y-1 text-xs">
              <span>名稱</span>
              <input className="settings-input" value={channel.name}
                onChange={(event) => updateChannel(channel.id, { name: event.target.value })} />
            </label>
            <label className="space-y-1 text-xs">
              <span>Base URL</span>
              <input className="settings-input" value={channel.base_url}
                onChange={(event) => updateChannel(channel.id, { base_url: event.target.value })} />
            </label>
            <label className="space-y-1 text-xs md:col-span-2">
              <span>API Key {channel.has_api_key ? "（已保存；留空保留）" : "（本地 loopback 可留空）"}</span>
              <input className="settings-input" type="password" autoComplete="new-password" value={keys[channel.id] ?? ""}
                onChange={(event) => {
                  setKeys((items) => ({ ...items, [channel.id]: event.target.value }));
                  setClearKeys((items) => ({ ...items, [channel.id]: false }));
                  markDirty(channel.id);
                }} />
              {channel.has_api_key ? (
                <button type="button" className="admin-btn admin-btn-secondary mt-2"
                  onClick={() => {
                    setKeys((items) => ({ ...items, [channel.id]: "" }));
                    setClearKeys((items) => ({ ...items, [channel.id]: !clearKeys[channel.id] }));
                    markDirty(channel.id);
                  }}>
                  {clearKeys[channel.id] ? "取消清除 API Key" : "清除此渠道 API Key"}
                </button>
              ) : null}
            </label>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-[var(--admin-muted)]">已選模型：{channel.models.length} 個</span>
            <button type="button" className="admin-btn admin-btn-secondary"
              disabled={busyId === channel.id || !savedIds.includes(channel.id) || Boolean(dirtyIds[channel.id])}
              onClick={() => void refreshModels(channel)}>
              <RefreshCw className={`mr-1 h-3.5 w-3.5 ${busyId === channel.id ? "animate-spin" : ""}`} />
              {busyId === channel.id ? "讀取中…" : dirtyIds[channel.id] || !savedIds.includes(channel.id) ? "先儲存渠道" : "讀取 /models"}
            </button>
          </div>
          {discovered[channel.id]?.length ? (
            <div className="rounded-md bg-[var(--admin-soft)] p-3 space-y-2">
              <p className="text-xs font-medium">上游回傳候選（僅列目錄，尚未通過生成測試）</p>
              <div className="max-h-48 space-y-1 overflow-y-auto">
                {discovered[channel.id].map((model) => (
                  <label key={model.id} className="flex items-center gap-2 text-xs">
                    <input type="checkbox" checked={(selected[channel.id] ?? []).includes(model.id)}
                      onChange={(event) => setSelected((items) => ({
                        ...items,
                        [channel.id]: event.target.checked
                          ? [...(items[channel.id] ?? []), model.id]
                          : (items[channel.id] ?? []).filter((id) => id !== model.id),
                      }))} />
                    <span className="min-w-0 break-all">{model.label}</span>
                    <code className="ml-auto text-[10px] text-[var(--admin-muted)]">{model.id}</code>
                  </label>
                ))}
              </div>
              <button type="button" className="admin-btn admin-btn-secondary" onClick={() => applyDiscovered(channel)}>
                加入所選模型
              </button>
            </div>
          ) : null}
        </div>
      ))}
      <p className="text-[11px] leading-5 text-[var(--admin-muted)]">
        安全規則：雲端只接受 HTTPS 並要求獨立 Key；HTTP 只允許 localhost / 127.0.0.1 / ::1。停用渠道不會刪除憑證或歷史任務。模型目錄不等於已驗證支援。
      </p>
    </section>
  );
}
