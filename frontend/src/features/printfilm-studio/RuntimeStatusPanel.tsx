import { useCallback, useEffect, useRef, useState } from "react";
import { API_BASE } from "../../api/client";
import {
  fetchRuntimeStatus,
  presentModelReadiness,
  summarizeRuntimeHealth,
  type RuntimeStatusPayload,
} from "./runtimeStatus";

export function RuntimeStatusPanel() {
  const [data, setData] = useState<RuntimeStatusPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const pending = useRef<AbortController | null>(null);
  const load = useCallback(async (probe: boolean) => {
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true);
    const result = await fetchRuntimeStatus((url) => fetch(API_BASE + url, {signal: controller.signal}), { probe });
    if (controller.signal.aborted) return;
    setData(result.data);
    setError(result.error);
    setLoading(false);
  }, []);

  useEffect(() => {
    void load(false);
    return () => pending.current?.abort();
  }, [load]);

  const summary = summarizeRuntimeHealth(data, error);

  return (
    <section className="pf-runtime-status" aria-label="本地运行状态">
      <div className="pf-runtime-status__header">
        <strong data-tone={summary.tone}>{summary.headline}</strong>
        <button type="button" disabled={loading} onClick={() => void load(true)}>
          {loading ? "探测中…" : "即时探测"}
        </button>
      </div>
      {data && <p>使用中的 GPU 租約 {data.gpu.active_lease_count} · 探測只檢查引擎與模型狀態，實機推論驗證請查看下方模型清單。</p>}
      {summary.issues.length > 0 ? (
        <ul className="pf-runtime-status__issues">
          {summary.issues.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      ) : null}
      {data?.local_providers.length ? (
        <div className="pf-runtime-status__providers">
          {data.local_providers.map((provider) => (
            <div key={provider.channel_id}>
              <span>{provider.name} ({provider.protocol})</span>
              {provider.models.map((m) => {
                const pres = presentModelReadiness(m.readiness);
                return (
                  <span key={`${provider.channel_id}:${m.model_id}`} data-tone={pres.tone}>
                    {" "}· {m.model_id}: {pres.label}
                  </span>
                );
              })}
            </div>
          ))}
        </div>
      ) : null}
    </section>
  );
}
