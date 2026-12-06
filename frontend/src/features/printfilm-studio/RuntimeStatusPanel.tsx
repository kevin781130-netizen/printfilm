import { useCallback, useEffect, useState } from "react";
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

  const load = useCallback(async (probe: boolean) => {
    setLoading(true);
    const result = await fetchRuntimeStatus((url) => fetch(url), { probe });
    setData(result.data);
    setError(result.error);
    setLoading(false);
  }, []);

  useEffect(() => {
    void load(false);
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
