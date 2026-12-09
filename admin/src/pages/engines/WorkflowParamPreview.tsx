import { formFields, type ParamSpec } from "@/lib/workflowMapping";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** 依 Workflow 的參數規格動態產生預覽表單（使用者端生成頁使用同一份規格；此處僅供管理員確認）。 */
export function WorkflowParamPreview({ parameters }: { parameters: Record<string, Omit<ParamSpec, "targets">> }) {
  const fields = formFields(parameters);
  if (!fields.length) return <p className="text-xs text-[var(--admin-muted)]">此 Workflow 沒有可調整的參數。</p>;
  return (
    <div className="grid gap-3 sm:grid-cols-2" data-testid="workflow-param-preview">
      {fields.map((f) => (
        <div key={f.name} className={f.name === "prompt" ? "grid gap-1.5 sm:col-span-2" : "grid gap-1.5"}>
          <Label>{f.label}{f.required ? " *" : ""}{f.advanced ? "（進階）" : ""}</Label>
          {f.type === "string" ? <textarea className="min-h-16 rounded-xl border border-[var(--admin-border)] p-2 text-sm" disabled placeholder="使用者輸入的提示詞" />
            : f.type === "enum" ? <select className="h-10 rounded-xl border border-[var(--admin-border)] px-2 text-sm" disabled>{(f.choices ?? []).map((c) => <option key={c}>{c}</option>)}</select>
            : <Input disabled type="number" placeholder={f.type === "seed" ? "留空＝隨機" : String(f.default ?? "")} />}
          {f.min !== undefined || f.max !== undefined ? <span className="text-xs text-[var(--admin-muted)]">範圍 {f.min ?? "–"} ～ {f.max ?? "–"}{f.step ? `，每 ${f.step} 一格` : ""}</span> : null}
        </div>
      ))}
    </div>
  );
}
