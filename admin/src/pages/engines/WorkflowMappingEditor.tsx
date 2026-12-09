import { Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { outputNodeIds, scalarInputs, TASK_CATEGORIES, type ApiPromptMap, type WorkflowMapping } from "@/lib/workflowMapping";
import { WorkflowParamPreview } from "./WorkflowParamPreview";

type Props = {
  prompt: ApiPromptMap;
  objectInfo: Record<string, any>;
  mapping: WorkflowMapping;
  onChange: (next: WorkflowMapping) => void;
};

/** LoRA 候選：ComfyUI 目前可用的 LoRA 檔名（取自 LoraLoaderModelOnly／LoraLoader 的選項）。 */
function availableLoras(objectInfo: Record<string, any>): string[] {
  const spec = objectInfo.LoraLoaderModelOnly ?? objectInfo.LoraLoader;
  const options = spec?.input?.required?.lora_name?.[0];
  return Array.isArray(options) ? options.map(String) : [];
}

/** Workflow 錨點映射編輯器：參數錨點、必要模型、輸出節點、LoRA 插入點與相容 LoRA、動態參數預覽。 */
export function WorkflowMappingEditor({ prompt, objectInfo, mapping, onChange }: Props) {
  const patch = (next: Partial<WorkflowMapping>) => onChange({ ...mapping, ...next });
  const scalars = scalarInputs(prompt);
  const anchorKey = (node: string, input: string) => `${node}::${input}`;
  const outputs = outputNodeIds(prompt, objectInfo);
  const loras = availableLoras(objectInfo);
  const category = TASK_CATEGORIES.find((c) => c.value === mapping.task_category);

  return (
    <div className="grid gap-5">
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <Label>任務類型</Label>
          <Select value={mapping.task_category} onChange={(e) => patch({ task_category: e.target.value, output_type: TASK_CATEGORIES.find((c) => c.value === e.target.value)?.output ?? "image" })}>
            {TASK_CATEGORIES.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
          </Select>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="wf-served">對應的本機模型 ID（served model）</Label>
          <Input id="wf-served" value={mapping.served_model_ids.join(",")} placeholder="例如 minimax-h3-image"
            onChange={(e) => patch({ served_model_ids: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) })} />
        </div>
      </div>

      <section className="grid gap-2">
        <h4 className="text-sm font-semibold">參數錨點</h4>
        <p className="text-xs text-[var(--admin-muted)]">每個參數對應到 Workflow 內一個「非連線」的輸入。提示詞為必填；其餘可移除。</p>
        {Object.entries(mapping.parameters).map(([name, spec]) => (
          <div key={name} className="flex flex-wrap items-center gap-2 rounded-xl border border-[var(--admin-border)] p-2 text-sm">
            <span className="w-20 font-medium" data-no-convert>{name}</span>
            <Select className="min-w-56 flex-1" value={spec.targets[0] ? anchorKey(...spec.targets[0]) : ""}
              onChange={(e) => { const [node, input] = e.target.value.split("::"); patch({ parameters: { ...mapping.parameters, [name]: { ...spec, targets: [[node, input]] } } }); }}>
              <option value="">（未指定）</option>
              {scalars.map((s) => <option key={anchorKey(s.node, s.input)} value={anchorKey(s.node, s.input)}>{s.node}．{s.cls}．{s.input}</option>)}
            </Select>
            {name !== "prompt" ? <Button type="button" size="sm" variant="secondary" aria-label={`移除參數 ${name}`}
              onClick={() => { const { [name]: _removed, ...rest } = mapping.parameters; patch({ parameters: rest }); }}><Trash2 className="size-4" /></Button> : null}
          </div>
        ))}
      </section>

      <section className="grid gap-2">
        <h4 className="text-sm font-semibold">必要模型（用於依賴檢查與模型庫狀態）</h4>
        {mapping.required_models.map((m, i) => (
          <div key={`${m.node}-${m.input}`} className="flex flex-wrap items-center gap-2 rounded-xl border border-[var(--admin-border)] p-2 text-sm">
            <span data-no-convert>{m.node}．{String(prompt[m.node]?.class_type)}．{m.input}</span>
            <span className="text-xs text-[var(--admin-muted)]" data-no-convert>{String(prompt[m.node]?.inputs?.[m.input])}</span>
            <Button type="button" size="sm" variant="secondary" aria-label="移除必要模型" className="ml-auto"
              onClick={() => patch({ required_models: mapping.required_models.filter((_, j) => j !== i) })}><Trash2 className="size-4" /></Button>
          </div>
        ))}
      </section>

      <section className="grid gap-2">
        <h4 className="text-sm font-semibold">輸出節點</h4>
        <Select value={mapping.outputs[0]?.node ?? ""} onChange={(e) => patch({ outputs: e.target.value ? [{ node: e.target.value, kind: mapping.output_type }] : [] })}>
          <option value="">（請選擇）</option>
          {outputs.map((id) => <option key={id} value={id}>{id}．{prompt[id].class_type}</option>)}
        </Select>
        {!outputs.length ? <p className="text-xs text-[#aa3d37]">找不到輸出節點（SaveImage／SaveVideo 等），這份 Workflow 無法產生檔案。</p> : null}
      </section>

      {category && category.value !== "text_to_image" && category.value !== "text_to_video" ? (
        <section className="grid gap-2">
          <h4 className="text-sm font-semibold">參考圖錨點</h4>
          {mapping.reference_media.length ? mapping.reference_media.map((r) => (
            <div key={r.node} className="rounded-xl border border-[var(--admin-border)] p-2 text-sm" data-no-convert>{r.label}：節點 {r.node}（LoadImage）</div>
          )) : <p className="text-xs text-[#aa3d37]">沒有 LoadImage 節點，無法接收參考圖。</p>}
        </section>
      ) : null}

      <section className="grid gap-2">
        <h4 className="text-sm font-semibold">LoRA</h4>
        {mapping.lora_anchors.length ? mapping.lora_anchors.map((a) => (
          <div key={a.id} className="rounded-xl border border-[var(--admin-border)] p-2 text-sm">
            插入點：{a.label}（<span data-no-convert>節點 {a.model[0]}，{a.kind === "model_clip" ? "MODEL＋CLIP" : "僅 MODEL"}</span>）
          </div>
        )) : <p className="text-xs text-[var(--admin-muted)]">沒有可辨識的 LoRA 插入點；此 Workflow 不接受 LoRA。</p>}
        {mapping.lora_anchors.length ? (
          <>
            <Label>相容的 LoRA（只有勾選的可在使用者端選用）</Label>
            <div className="grid gap-1.5">
              {loras.length === 0 ? <p className="text-xs text-[var(--admin-muted)]">目前 ComfyUI 沒有可用的 LoRA 檔案。</p> : null}
              {loras.map((name) => {
                const on = mapping.lora_policy.compatible_loras.includes(name);
                return (
                  <label key={name} className="flex items-center gap-2 text-sm">
                    <Switch checked={on} aria-label={`相容 ${name}`}
                      onCheckedChange={(v) => patch({ lora_policy: { compatible_loras: v ? [...mapping.lora_policy.compatible_loras, name] : mapping.lora_policy.compatible_loras.filter((n) => n !== name) } })} />
                    <span data-no-convert>{name}</span>
                  </label>
                );
              })}
            </div>
          </>
        ) : null}
      </section>

      <section className="grid gap-2">
        <h4 className="text-sm font-semibold">使用者端參數表單預覽</h4>
        <WorkflowParamPreview parameters={mapping.parameters} />
      </section>
    </div>
  );
}

