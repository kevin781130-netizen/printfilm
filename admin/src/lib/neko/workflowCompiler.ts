// Extracted from Neko Workbench src/core/workflowCompiler.ts (v1.2.5, commit 76424ef11d99110d3fead2c27d10c7f18521f0fe), MIT License.
// Modification: import specifiers point to ./types.ts and ./baseModelClassifier.ts. No logic changes.
import type {
  BaseModelRule,
  DynamicNodeStage,
  DynamicWidgetField,
  EditableControl,
  ModelCategory,
  PowerLoraSlot,
  SanitizeReport,
  WorkflowCategory,
  WorkflowModelDep,
  WorkflowOverrides
} from './types.ts';
import {
  classifyBaseModelName,
  extractCleanModelFallbackName,
  mapBaseModelToFamily
} from './baseModelClassifier.ts';

const DIFFUSION_LOADER_FIELD_DEFAULTS: Record<string, string> = {
  UNETLoader: 'unet_name',
  UnetLoaderGGUF: 'unet_name',
  UNETLoaderGGUF: 'unet_name',
  DiffusionModelLoader: 'model_name',
  DiffusionModelLoaderKJ: 'model_name',
  WanVideoModelLoader: 'model',
  HunyuanVideoModelLoader: 'model',
  HyVideoModelLoader: 'model',
  LTXVLoader: 'model_name',
  NunchakuFluxDiTLoader: 'model_path',
  NunchakuQwenImageDiTLoader: 'model_name'
};

const CHECKPOINT_LOADER_FIELD_DEFAULTS: Record<string, string> = {
  CheckpointLoaderSimple: 'ckpt_name',
  CheckpointLoader: 'ckpt_name',
  CheckpointLoaderNF4: 'ckpt_name',
  ImageOnlyCheckpointLoader: 'ckpt_name',
  unCLIPCheckpointLoader: 'ckpt_name',
  CheckpointLoaderSimpleShared: 'ckpt_name'
};

function inferLoaderFieldName(node: LiteGraphNode, fallbackField: string): string {
  for (const inp of node.inputs ?? []) {
    if (inp.widget?.name) {
      return inp.widget.name;
    }
  }
  return fallbackField;
}

interface LiteGraphNode {
  id: number;
  type: string;
  title?: string;
  mode?: number;
  pos?: number[] | { 0?: number; 1?: number };
  inputs?: Array<{
    name: string;
    type?: string;
    link?: number | null;
    widget?: { name: string };
  }>;
  outputs?: Array<{
    name?: string;
    type?: string;
    links?: number[] | null;
  }>;
  widgets_values?: unknown[] | Record<string, unknown>;
}

interface LiteGraphGroup {
  title?: string;
  bounding?: [number, number, number, number];
}

interface SubgraphLinkObj {
  id: number;
  origin_id: number;
  origin_slot: number;
  target_id: number;
  target_slot: number;
  type?: string;
}

interface SubgraphDefinition {
  id: string;
  name?: string;
  inputs?: Array<{ id?: string; name: string; type?: string; linkIds?: number[] }>;
  outputs?: Array<{ id?: string; name: string; type?: string; linkIds?: number[] }>;
  nodes?: LiteGraphNode[];
  links?: Array<SubgraphLinkObj | [number, number, number, number, number, string]>;
  inputNode?: { id?: number };
  outputNode?: { id?: number };
}

interface LiteGraphWorkflow {
  nodes?: LiteGraphNode[];
  links?: Array<[number, number, number, number, number, string]>;
  groups?: LiteGraphGroup[];
  definitions?: {
    subgraphs?: SubgraphDefinition[];
  };
}

export interface ApiPromptNode {
  class_type: string;
  inputs: Record<string, unknown>;
  _meta?: { title?: string };
}

export type ApiPrompt = Record<string, ApiPromptNode>;

interface WidgetFieldSpec {
  name: string;
  type: 'INT' | 'FLOAT' | 'STRING' | 'BOOLEAN' | 'COMBO';
  hasControlAfterGenerate?: boolean;
}

const UI_ONLY_NODE_TYPES = new Set([
  'MarkdownNote',
  'Note',
  'PrimitiveNode',
  'Label (rgthree)',
  'Fast Groups Bypasser (rgthree)',
  'Fast Groups Muter (rgthree)'
]);
const SKIP_DYNAMIC_CONTROL_TYPES = new Set([
  ...UI_ONLY_NODE_TYPES,
  'Reroute',
  'PreviewImage',
  'VHS_VideoCombine'
]);
const CONTROL_AFTER_GENERATE_VALUES = new Set(['fixed', 'increment', 'decrement', 'randomize']);

const LINK_ONLY_TYPES = new Set([
  'MODEL',
  'CLIP',
  'VAE',
  'CONDITIONING',
  'LATENT',
  'IMAGE',
  'MASK',
  'CONTROL_NET',
  'SIGMAS',
  'GUIDER',
  'NOISE',
  'SAMPLER',
  'SCHEDULER',
  'UPSCALE_MODEL',
  'CLIP_VISION',
  'CLIP_VISION_OUTPUT',
  'STYLE_MODEL',
  'AUDIO',
  '*'
]);

const FALLBACK_WIDGET_SPECS: Record<string, WidgetFieldSpec[]> = {
  UNETLoader: [
    { name: 'unet_name', type: 'COMBO' },
    { name: 'weight_dtype', type: 'COMBO' }
  ],
  CheckpointLoaderSimple: [{ name: 'ckpt_name', type: 'COMBO' }],
  ModelAttentionBackend: [{ name: 'backend', type: 'COMBO' }],
  CLIPLoader: [
    { name: 'clip_name', type: 'COMBO' },
    { name: 'type', type: 'COMBO' },
    { name: 'device', type: 'COMBO' }
  ],
  VAELoader: [{ name: 'vae_name', type: 'COMBO' }],
  LoraLoaderModelOnly: [
    { name: 'lora_name', type: 'COMBO' },
    { name: 'strength_model', type: 'FLOAT' }
  ],
  LoraLoader: [
    { name: 'lora_name', type: 'COMBO' },
    { name: 'strength_model', type: 'FLOAT' },
    { name: 'strength_clip', type: 'FLOAT' }
  ],
  ResolutionSelector: [
    { name: 'aspect_ratio', type: 'COMBO' },
    { name: 'megapixels', type: 'COMBO' },
    { name: 'divisible_by', type: 'COMBO' }
  ],
  EmptyLatentImage: [
    { name: 'width', type: 'INT' },
    { name: 'height', type: 'INT' },
    { name: 'batch_size', type: 'INT' }
  ],
  EmptyFlux2LatentImage: [
    { name: 'width', type: 'INT' },
    { name: 'height', type: 'INT' },
    { name: 'batch_size', type: 'INT' }
  ],
  CLIPTextEncode: [{ name: 'text', type: 'STRING' }],
  KSampler: [
    { name: 'seed', type: 'INT', hasControlAfterGenerate: true },
    { name: 'steps', type: 'INT' },
    { name: 'cfg', type: 'FLOAT' },
    { name: 'sampler_name', type: 'COMBO' },
    { name: 'scheduler', type: 'COMBO' },
    { name: 'denoise', type: 'FLOAT' }
  ],
  VAEDecodeTiled: [
    { name: 'tile_size', type: 'INT' },
    { name: 'overlap', type: 'INT' },
    { name: 'temporal_size', type: 'INT' },
    { name: 'temporal_overlap', type: 'INT' }
  ],
  VAEEncodeTiled: [
    { name: 'tile_size', type: 'INT' },
    { name: 'overlap', type: 'INT' },
    { name: 'temporal_size', type: 'INT' },
    { name: 'temporal_overlap', type: 'INT' }
  ],
  SaveImage: [{ name: 'filename_prefix', type: 'STRING' }],
  PreviewImage: [],
  ImageScaleBy: [
    { name: 'upscale_method', type: 'COMBO' },
    { name: 'scale_by', type: 'FLOAT' }
  ],
  SeedVR2PostProcessing: [{ name: 'color_correction_method', type: 'COMBO' }],
  PrimitiveBoolean: [{ name: 'value', type: 'BOOLEAN' }],
  PrimitiveInt: [{ name: 'value', type: 'INT', hasControlAfterGenerate: true }],
  PrimitiveFloat: [{ name: 'value', type: 'FLOAT' }],
  PrimitiveStringMultiline: [{ name: 'value', type: 'STRING' }],
  RandomNoise: [{ name: 'noise_seed', type: 'INT', hasControlAfterGenerate: true }],
  BasicScheduler: [
    { name: 'scheduler', type: 'COMBO' },
    { name: 'steps', type: 'INT' },
    { name: 'denoise', type: 'FLOAT' }
  ],
  ImageScaleToTotalPixels: [
    { name: 'upscale_method', type: 'COMBO' },
    { name: 'megapixels', type: 'FLOAT' },
    { name: 'resolution_steps', type: 'INT' }
  ],
  Krea2ControlLoRALoader: [
    { name: 'control_lora_name', type: 'COMBO' },
    { name: 'strength', type: 'FLOAT' }
  ],
  ComfySwitchNode: [{ name: 'switch', type: 'BOOLEAN' }],
  LoadImage: [{ name: 'image', type: 'COMBO' }],
  VNCCS_PoseStudio: [
    { name: 'pose_data', type: 'STRING' },
    { name: 'captured_image', type: 'STRING' }
  ],
  Krea2ControlImageEncode: [
    { name: 'resize_mode', type: 'COMBO' },
    { name: 'resize_method', type: 'COMBO' },
    { name: 'crop_position', type: 'COMBO' },
    { name: 'preprocess_mode', type: 'COMBO' },
    { name: 'normalization_mode', type: 'COMBO' },
    { name: 'invert', type: 'BOOLEAN' },
    { name: 'batch_mode', type: 'COMBO' }
  ],
  DepthAnythingV2Preprocessor: [
    { name: 'ckpt_name', type: 'COMBO' },
    { name: 'resolution', type: 'INT' }
  ],
  ModelSamplingAuraFlow: [{ name: 'shift', type: 'FLOAT' }],
  K2EditorialBuilder: [
    { name: '随机种子', type: 'INT', hasControlAfterGenerate: true },
    { name: '每次重随机', type: 'BOOLEAN' },
    { name: '角色', type: 'STRING' },
    { name: '母题', type: 'COMBO' },
    { name: '画幅', type: 'COMBO' },
    { name: '服装', type: 'COMBO' },
    { name: '单品', type: 'STRING' },
    { name: '覆盖提示词', type: 'STRING' },
    { name: '画面英文文字', type: 'STRING' },
    { name: '画面不显示英文', type: 'BOOLEAN' },
    { name: '画面文字模式', type: 'COMBO' },
    { name: '角色随机池', type: 'COMBO' },
    { name: '角色随机作品', type: 'STRING' },
    { name: '场景随机池', type: 'COMBO' },
    { name: 'LORA服装触发词', type: 'BOOLEAN' },
    { name: '锁定发色', type: 'BOOLEAN' }
  ],
  XB_ImageParamsMaster: [
    { name: 'aspect_ratio', type: 'COMBO' },
    { name: 'width', type: 'INT' },
    { name: 'height', type: 'INT' },
    { name: 'batch_size', type: 'INT' },
    { name: 'strength_float', type: 'FLOAT' },
    { name: 'strength_int', type: 'INT' }
  ],
  XB_ROCmVAEDecode: [
    { name: 'tile', type: 'INT' },
    { name: 'overlap', type: 'INT' },
    { name: 'cleanup', type: 'COMBO' }
  ],
  XB_SageAttentionAccelerator: [{ name: 'preset', type: 'COMBO' }],
  XB_UNetBlockSwap: [{ name: 'blocks_to_swap', type: 'INT' }],
  StringConcatenate: [
    { name: 'string_a', type: 'STRING' },
    { name: 'string_b', type: 'STRING' },
    { name: 'delimiter', type: 'STRING' }
  ],
  ConditioningZeroOut: [],
  'TriggerWord Toggle (LoraManager)': [
    { name: 'group_mode', type: 'BOOLEAN' },
    { name: 'default_active', type: 'BOOLEAN' },
    { name: 'allow_strength_adjustment', type: 'BOOLEAN' }
  ]
};

function parseBooleanLike(value: unknown): boolean {
  if (typeof value === 'boolean') return value;
  if (typeof value === 'string') return value.trim().toLowerCase() === 'true';
  return Boolean(value);
}

function coerceWidgetValue(value: unknown, type: WidgetFieldSpec['type']): unknown {
  if (type === 'BOOLEAN') return parseBooleanLike(value);
  if (type === 'INT') {
    const n = typeof value === 'number' ? value : Number(value);
    return Number.isFinite(n) ? Math.trunc(n) : 0;
  }
  if (type === 'FLOAT') {
    const n = typeof value === 'number' ? value : Number(value);
    return Number.isFinite(n) ? n : 0;
  }
  if (type === 'STRING' || type === 'COMBO') {
    return value == null ? '' : String(value);
  }
  return value;
}

export function parseLoraManagerSlots(widgetsValues: unknown): PowerLoraSlot[] {
  if (!Array.isArray(widgetsValues)) return [];
  for (const item of widgetsValues) {
    if (!Array.isArray(item)) continue;
    const slots: PowerLoraSlot[] = [];
    for (const entry of item) {
      if (
        entry &&
        typeof entry === 'object' &&
        !Array.isArray(entry) &&
        typeof (entry as Record<string, unknown>).name === 'string'
      ) {
        const rec = entry as Record<string, unknown>;
        const strength = Number(rec.strength ?? 1.0);
        const clipStrength =
          rec.clipStrength != null ? Number(rec.clipStrength) : strength;
        slots.push({
          index: slots.length + 1,
          on: rec.active !== false,
          lora: String(rec.name),
          strength: Number.isFinite(strength) ? strength : 1.0,
          strengthTwo: Number.isFinite(clipStrength) ? clipStrength : strength
        });
      }
    }
    if (slots.length > 0) return slots;
  }
  return [];
}

export function formatLoraManagerText(slots: PowerLoraSlot[]): string {
  return slots
    .map((s) => {
      const str = Number(s.strength ?? 1.0).toFixed(2);
      const clipStr = s.strengthTwo != null ? Number(s.strengthTwo).toFixed(2) : null;
      return clipStr != null ? `<lora:${s.lora}:${str}:${clipStr}>` : `<lora:${s.lora}:${str}>`;
    })
    .join(' ');
}

function normalizeSubgraphLink(
  raw: SubgraphLinkObj | [number, number, number, number, number, string]
): SubgraphLinkObj | null {
  if (Array.isArray(raw)) {
    if (raw.length < 5) return null;
    return {
      id: Number(raw[0]),
      origin_id: Number(raw[1]),
      origin_slot: Number(raw[2]),
      target_id: Number(raw[3]),
      target_slot: Number(raw[4]),
      type: raw[5] ? String(raw[5]) : '*'
    };
  }
  if (raw && typeof raw === 'object') {
    return {
      id: Number(raw.id),
      origin_id: Number(raw.origin_id),
      origin_slot: Number(raw.origin_slot),
      target_id: Number(raw.target_id),
      target_slot: Number(raw.target_slot),
      type: raw.type ? String(raw.type) : '*'
    };
  }
  return null;
}

function setNodeWidgetValueByInput(
  node: LiteGraphNode,
  targetSlot: number,
  val: unknown
): void {
  const targetInput = node.inputs?.[targetSlot];
  if (!targetInput) return;
  const widgetName = targetInput.widget?.name || targetInput.name;

  if (
    node.widgets_values != null &&
    !Array.isArray(node.widgets_values) &&
    typeof node.widgets_values === 'object'
  ) {
    (node.widgets_values as Record<string, unknown>)[widgetName] = val;
    return;
  }

  if (!Array.isArray(node.widgets_values)) {
    node.widgets_values = [];
  }

  const wv = node.widgets_values;
  let wi = 0;
  for (let i = 0; i < (node.inputs?.length ?? 0); i++) {
    const inp = node.inputs![i];
    const hasWidget =
      Boolean(inp.widget?.name) || Boolean(inp.type && !LINK_ONLY_TYPES.has(inp.type));
    if (!hasWidget) continue;
    if (i === targetSlot) {
      wv[wi] = val;
      return;
    }
    wi += 1;
    if (
      wi < wv.length &&
      typeof wv[wi] === 'string' &&
      CONTROL_AFTER_GENERATE_VALUES.has(String(wv[wi]))
    ) {
      wi += 1;
    }
  }
}

export function flattenSubgraphs(rawWorkflow: unknown): LiteGraphWorkflow {
  if (!rawWorkflow || typeof rawWorkflow !== 'object') return {};
  const wf = rawWorkflow as LiteGraphWorkflow;
  const subgraphs = Array.isArray(wf.definitions?.subgraphs)
    ? wf.definitions!.subgraphs
    : [];
  if (subgraphs.length === 0) return wf;

  const subgraphMap = new Map<string, SubgraphDefinition>();
  for (const sg of subgraphs) {
    if (sg && sg.id) subgraphMap.set(sg.id, sg);
  }
  if (subgraphMap.size === 0) return wf;

  const topNodes = Array.isArray(wf.nodes) ? wf.nodes : [];
  if (!topNodes.some((n) => n && subgraphMap.has(n.type))) {
    return wf;
  }

  const clone = JSON.parse(JSON.stringify(wf)) as LiteGraphWorkflow;

  for (let depth = 0; depth < 8; depth++) {
    const currentNodes = Array.isArray(clone.nodes) ? clone.nodes : [];
    let currentLinks = Array.isArray(clone.links) ? clone.links : [];
    const hasSubgraphNode = currentNodes.some((n) => n && subgraphMap.has(n.type));
    if (!hasSubgraphNode) break;

    const usedNodeIds = new Set<number>();
    let maxNodeId = 0;
    for (const n of currentNodes) {
      if (n && typeof n.id === 'number') {
        usedNodeIds.add(n.id);
        if (n.id > maxNodeId) maxNodeId = n.id;
      }
    }
    let maxLinkId = 0;
    for (const l of currentLinks) {
      if (Array.isArray(l) && typeof l[0] === 'number' && l[0] > maxLinkId) {
        maxLinkId = l[0];
      }
    }

    const outerNodeMap = new Map<number, LiteGraphNode>();
    for (const n of currentNodes) {
      if (n) outerNodeMap.set(n.id, n);
    }

    const outerLinkMap = new Map<number, [number, number, number, number, number, string]>();
    for (const l of currentLinks) {
      if (Array.isArray(l) && l.length >= 5) {
        outerLinkMap.set(l[0], l);
      }
    }

    const nextNodes: LiteGraphNode[] = [];
    const addedLinks: Array<[number, number, number, number, number, string]> = [];
    const removedOuterIds = new Set<number>();
    const flattenedOutputs = new Map<
      number,
      Map<number, { originId: number; originSlot: number }>
    >();

    for (const outerNode of currentNodes) {
      if (!outerNode) continue;
      const sg = subgraphMap.get(outerNode.type);
      if (!sg) {
        nextNodes.push(outerNode);
        continue;
      }

      removedOuterIds.add(outerNode.id);
      const inputNodeId = sg.inputNode?.id ?? -10;
      const outputNodeId = sg.outputNode?.id ?? -20;

      const innerIdMap = new Map<number, number>();
      const clonedInnerMap = new Map<number, LiteGraphNode>();
      for (const sn of sg.nodes ?? []) {
        if (!sn) continue;
        let assignedId = sn.id;
        if (usedNodeIds.has(assignedId)) {
          maxNodeId += 1;
          assignedId = maxNodeId;
        }
        usedNodeIds.add(assignedId);
        if (assignedId > maxNodeId) maxNodeId = assignedId;
        innerIdMap.set(sn.id, assignedId);

        const innerClone = JSON.parse(JSON.stringify(sn)) as LiteGraphNode;
        innerClone.id = assignedId;
        if (outerNode.mode === 2 || outerNode.mode === 4) {
          innerClone.mode = outerNode.mode;
        }
        clonedInnerMap.set(assignedId, innerClone);
      }

      // Map outerNode input slot index -> widget value
      const outerSlotValues = new Map<number, unknown>();
      if (
        outerNode.widgets_values != null &&
        !Array.isArray(outerNode.widgets_values) &&
        typeof outerNode.widgets_values === 'object'
      ) {
        const obj = outerNode.widgets_values as Record<string, unknown>;
        (outerNode.inputs ?? []).forEach((inp, idx) => {
          const key = inp.widget?.name || inp.name;
          if (key in obj) outerSlotValues.set(idx, obj[key]);
        });
      } else {
        const wv = Array.isArray(outerNode.widgets_values) ? outerNode.widgets_values : [];
        let wi = 0;
        (outerNode.inputs ?? []).forEach((inp, idx) => {
          const hasWidget =
            Boolean(inp.widget?.name) || Boolean(inp.type && !LINK_ONLY_TYPES.has(inp.type));
          if (!hasWidget) return;
          if (wi < wv.length) {
            outerSlotValues.set(idx, wv[wi]);
            wi += 1;
            if (
              wi < wv.length &&
              typeof wv[wi] === 'string' &&
              CONTROL_AFTER_GENERATE_VALUES.has(String(wv[wi]))
            ) {
              wi += 1;
            }
          }
        });
      }

      const outputMap = new Map<number, { originId: number; originSlot: number }>();

      for (const rawLink of sg.links ?? []) {
        const link = normalizeSubgraphLink(rawLink);
        if (!link) continue;

        if (link.origin_id === inputNodeId) {
          const outerInput = outerNode.inputs?.[link.origin_slot];
          const mappedTargetId = innerIdMap.get(link.target_id);
          const targetNode = mappedTargetId != null ? clonedInnerMap.get(mappedTargetId) : undefined;
          const targetInput = targetNode?.inputs?.[link.target_slot];
          if (!targetNode || !targetInput || mappedTargetId == null) continue;

          if (outerInput?.link != null) {
            const outerLink = outerLinkMap.get(outerInput.link);
            if (outerLink) {
              maxLinkId += 1;
              const newLinkId = maxLinkId;
              const linkType = link.type || outerLink[5] || '*';
              addedLinks.push([
                newLinkId,
                outerLink[1],
                outerLink[2],
                mappedTargetId,
                link.target_slot,
                linkType
              ]);
              targetInput.link = newLinkId;
              const srcNode = outerNodeMap.get(outerLink[1]);
              const srcOut = srcNode?.outputs?.[outerLink[2]];
              if (srcOut) {
                srcOut.links = Array.isArray(srcOut.links)
                  ? [...srcOut.links, newLinkId]
                  : [newLinkId];
              }
            }
          } else {
            targetInput.link = null;
            if (outerSlotValues.has(link.origin_slot)) {
              setNodeWidgetValueByInput(
                targetNode,
                link.target_slot,
                outerSlotValues.get(link.origin_slot)
              );
            }
          }
          continue;
        }

        if (link.target_id === outputNodeId) {
          const mappedOriginId = innerIdMap.get(link.origin_id);
          if (mappedOriginId != null) {
            outputMap.set(link.target_slot, {
              originId: mappedOriginId,
              originSlot: link.origin_slot
            });
          }
          continue;
        }

        const mappedOriginId = innerIdMap.get(link.origin_id);
        const mappedTargetId = innerIdMap.get(link.target_id);
        if (mappedOriginId == null || mappedTargetId == null) continue;

        maxLinkId += 1;
        const newLinkId = maxLinkId;
        addedLinks.push([
          newLinkId,
          mappedOriginId,
          link.origin_slot,
          mappedTargetId,
          link.target_slot,
          link.type || '*'
        ]);
        const targetNode = clonedInnerMap.get(mappedTargetId);
        if (targetNode?.inputs?.[link.target_slot]) {
          targetNode.inputs[link.target_slot].link = newLinkId;
        }
        const originNode = clonedInnerMap.get(mappedOriginId);
        const originOut = originNode?.outputs?.[link.origin_slot];
        if (originOut) {
          originOut.links = Array.isArray(originOut.links)
            ? [...originOut.links, newLinkId]
            : [newLinkId];
        }
      }

      flattenedOutputs.set(outerNode.id, outputMap);
      for (const innerNode of clonedInnerMap.values()) {
        nextNodes.push(innerNode);
      }
    }

    const nextLinks: Array<[number, number, number, number, number, string]> = [];
    for (const l of currentLinks) {
      if (!Array.isArray(l) || l.length < 5) continue;
      if (removedOuterIds.has(l[3])) continue;
      const outMap = flattenedOutputs.get(l[1]);
      if (outMap) {
        const mapped = outMap.get(l[2]);
        if (mapped) {
          nextLinks.push([l[0], mapped.originId, mapped.originSlot, l[3], l[4], l[5]]);
        }
        continue;
      }
      nextLinks.push(l);
    }
    currentLinks = [...nextLinks, ...addedLinks];

    clone.nodes = nextNodes;
    clone.links = currentLinks;
  }

  return clone;
}

export function extractWorkflowNodeTypes(
  rawWorkflow: unknown
): Array<{ nodeType: string; count: number; titles: string[] }> {
  const wf = flattenSubgraphs(rawWorkflow);
  const nodes = Array.isArray(wf?.nodes) ? wf.nodes : [];
  const map = new Map<string, { count: number; titles: string[] }>();

  for (const node of nodes) {
    if (!node || !node.type) continue;
    if (node.mode === 2 || node.mode === 4) continue;
    if (UI_ONLY_NODE_TYPES.has(node.type) || node.type === 'Reroute') continue;
    const entry = map.get(node.type) || { count: 0, titles: [] };
    entry.count += 1;
    const t = node.title || node.type;
    if (!entry.titles.includes(t)) entry.titles.push(t);
    map.set(node.type, entry);
  }

  return Array.from(map.entries()).map(([nodeType, info]) => ({
    nodeType,
    count: info.count,
    titles: info.titles
  }));
}

export function parsePowerLoraSlots(widgetsValues: unknown): PowerLoraSlot[] {
  if (!Array.isArray(widgetsValues)) return [];
  const slots: PowerLoraSlot[] = [];
  for (const item of widgetsValues) {
    if (
      item &&
      typeof item === 'object' &&
      !Array.isArray(item) &&
      'lora' in item &&
      typeof (item as Record<string, unknown>).lora === 'string'
    ) {
      const rec = item as Record<string, unknown>;
      slots.push({
        index: slots.length + 1,
        on: Boolean(rec.on),
        lora: String(rec.lora),
        strength: Number(rec.strength ?? 1.0),
        strengthTwo: rec.strengthTwo != null ? Number(rec.strengthTwo) : null
      });
    }
  }
  return slots;
}

export const COMPILER_LOWERED_NODE_TYPES = new Set([
  'Lora Loader (LoraManager)',
  'TriggerWord Toggle (LoraManager)',
  'Power Lora Loader (rgthree)',
  'XB_ROCmVAEDecode',
  'XB_ImageParamsMaster',
  'XB_SageAttentionAccelerator',
  'XB_UNetBlockSwap'
]);

const MODEL_FILE_EXT_RE = /\.(safetensors|ckpt|pt|pth|bin|gguf|onnx|sft)$/i;

export function normalizeModelPathKey(raw: string): string {
  return String(raw || '')
    .normalize('NFC')
    .trim()
    .replace(/\\/g, '/')
    .replace(/\/+/g, '/')
    .replace(/^\/+|\/+$/g, '')
    .toLowerCase();
}

export function stripModelExtension(raw: string): string {
  return String(raw || '').trim().replace(MODEL_FILE_EXT_RE, '');
}

function getNormalizedBasename(normPath: string): string {
  const idx = normPath.lastIndexOf('/');
  return idx >= 0 ? normPath.slice(idx + 1) : normPath;
}

function canonicalModelStem(normPath: string): string {
  const baseNoExt = stripModelExtension(getNormalizedBasename(normPath));
  return baseNoExt.replace(/[\s_-]+/g, '_');
}

function splitSignificantTokens(stem: string): string[] {
  return stem
    .split(/[^a-z0-9\u4e00-\u9fa5]+/i)
    .map((t) => t.trim().toLowerCase())
    .filter((t) => t.length >= 4 && !/^\d+$/.test(t));
}

export function matchModelFilename(
  target: string,
  candidates: string[]
): { matched?: string; suggested?: string } {
  const cleanTarget = String(target || '').trim();
  if (!cleanTarget || candidates.length === 0) return {};

  if (candidates.includes(cleanTarget)) {
    return { matched: cleanTarget };
  }

  const targetNorm = normalizeModelPathKey(cleanTarget);
  const targetNormNoExt = stripModelExtension(targetNorm);
  const targetBase = getNormalizedBasename(targetNorm);
  const targetBaseNoExt = stripModelExtension(targetBase);
  const targetCanonical = canonicalModelStem(targetNorm);

  let relNoExtHit: string | undefined;
  let baseHit: string | undefined;
  let baseNoExtHit: string | undefined;
  let canonicalHit: string | undefined;

  for (const cand of candidates) {
    const candNorm = normalizeModelPathKey(cand);
    if (candNorm === targetNorm) {
      return { matched: cand };
    }
    if (!relNoExtHit && stripModelExtension(candNorm) === targetNormNoExt) {
      relNoExtHit = cand;
    }
    const candBase = getNormalizedBasename(candNorm);
    if (!baseHit && candBase === targetBase) {
      baseHit = cand;
    }
    if (!baseNoExtHit && stripModelExtension(candBase) === targetBaseNoExt) {
      baseNoExtHit = cand;
    }
    if (!canonicalHit && targetCanonical.length >= 2 && canonicalModelStem(candNorm) === targetCanonical) {
      canonicalHit = cand;
    }
  }

  if (relNoExtHit) return { matched: relNoExtHit };
  if (baseHit) return { matched: baseHit };
  if (baseNoExtHit) return { matched: baseNoExtHit };
  if (canonicalHit) return { matched: canonicalHit };

  if (targetBaseNoExt.length >= 3) {
    const targetTokens = splitSignificantTokens(targetBaseNoExt);
    let bestCand: string | undefined;
    let bestScore = 0;

    for (const cand of candidates) {
      const candStem = stripModelExtension(getNormalizedBasename(normalizeModelPathKey(cand)));
      let score = 0;
      if (candStem.includes(targetBaseNoExt) || targetBaseNoExt.includes(candStem)) {
        score += 10;
      }
      if (targetCanonical.length >= 5 && candStem.slice(0, 5) === targetCanonical.slice(0, 5)) {
        score += 5;
      }
      if (targetTokens.length > 0) {
        for (const tok of targetTokens) {
          if (candStem.includes(tok)) score += 3;
        }
      }
      if (score > bestScore) {
        bestScore = score;
        bestCand = cand;
      }
    }

    if (bestCand && bestScore >= 3) {
      return { suggested: bestCand };
    }
  }

  return {};
}

export function expandComfyDatePlaceholders(text: string, now = new Date()): string {
  const str = String(text || '');
  if (!str.includes('%')) return str;

  const pad = (n: number) => String(n).padStart(2, '0');
  const formatPattern = (pattern: string) =>
    pattern
      .replace(/yyyy/g, String(now.getFullYear()))
      .replace(/yy/g, String(now.getFullYear()).slice(-2))
      .replace(/MM/g, pad(now.getMonth() + 1))
      .replace(/dd/g, pad(now.getDate()))
      .replace(/HH/g, pad(now.getHours()))
      .replace(/hh/g, pad(now.getHours() % 12 || 12))
      .replace(/mm/g, pad(now.getMinutes()))
      .replace(/ss/g, pad(now.getSeconds()));

  return str
    .replace(/%date:([^%]+)%/gi, (_m, pat: string) => formatPattern(pat))
    .replace(/%date%/gi, () => formatPattern('yyyy-MM-dd'))
    .replace(/%time:([^%]+)%/gi, (_m, pat: string) => formatPattern(pat))
    .replace(/%time%/gi, () => formatPattern('HH-mm-ss'))
    .replace(/%year%/gi, String(now.getFullYear()))
    .replace(/%month%/gi, pad(now.getMonth() + 1))
    .replace(/%day%/gi, pad(now.getDate()))
    .replace(/%hour%/gi, pad(now.getHours()))
    .replace(/%minute%/gi, pad(now.getMinutes()))
    .replace(/%second%/gi, pad(now.getSeconds()));
}

export function extractComboOptionsFromSpec(rawSpec: unknown): string[] | undefined {
  if (!Array.isArray(rawSpec) || rawSpec.length === 0) return undefined;
  const first = rawSpec[0];
  if (Array.isArray(first)) {
    return first.map((x) => String(x));
  }
  if (first === 'COMBO' && rawSpec[1] && typeof rawSpec[1] === 'object') {
    const opts = (rawSpec[1] as { options?: unknown }).options;
    if (Array.isArray(opts)) {
      return opts.map((x) => String(x));
    }
  }
  return undefined;
}

export function resolveMatchingComboOption(rawValue: unknown, options?: string[]): unknown {
  if (!options || options.length === 0 || (typeof rawValue === 'object' && rawValue !== null)) {
    return rawValue;
  }
  const str = String(rawValue);
  if (options.includes(str)) return str;

  const trimmedLower = str.trim().toLowerCase();
  const ciHit = options.find((opt) => opt.trim().toLowerCase() === trimmedLower);
  if (ciHit !== undefined) return ciHit;

  const ratioMatch = str.trim().match(/^(\d+\s*:\s*\d+)/);
  if (ratioMatch) {
    const normRatio = ratioMatch[1].replace(/\s+/g, '');
    const ratioHit = options.find((opt) => {
      const m = opt.trim().match(/^(\d+\s*:\s*\d+)/);
      return m ? m[1].replace(/\s+/g, '') === normRatio : false;
    });
    if (ratioHit !== undefined) return ratioHit;
  }

  const num = Number(str);
  if (str.trim() !== '' && Number.isFinite(num)) {
    const numHit = options.find((opt) => {
      const optNum = Number(opt);
      return opt.trim() !== '' && Number.isFinite(optNum) && optNum === num;
    });
    if (numHit !== undefined) return numHit;
  }

  const modelHit = matchModelFilename(str, options).matched;
  if (modelHit !== undefined) return modelHit;

  return rawValue;
}

interface RichWidgetFieldSpec extends WidgetFieldSpec {
  options?: string[];
  min?: number;
  max?: number;
  step?: number;
  multiline?: boolean;
}

function getRichWidgetSpecsFromObjectInfo(
  nodeType: string,
  objectInfo: Record<string, any> | null
): RichWidgetFieldSpec[] | null {
  const def = objectInfo?.[nodeType];
  if (!def || !def.input) return null;

  const specs: RichWidgetFieldSpec[] = [];
  const sections = [def.input.required, def.input.optional];

  for (const sec of sections) {
    if (!sec || typeof sec !== 'object') continue;
    for (const [name, rawSpec] of Object.entries<any>(sec)) {
      if (!Array.isArray(rawSpec) || rawSpec.length === 0) continue;
      const typeOrOptions = rawSpec[0];
      const meta = (rawSpec[1] && typeof rawSpec[1] === 'object' ? rawSpec[1] : {}) as Record<
        string,
        unknown
      >;

      if (Array.isArray(typeOrOptions)) {
        specs.push({
          name,
          type: 'COMBO',
          options: typeOrOptions.map((x) => String(x))
        });
        continue;
      }

      if (typeof typeOrOptions === 'string' && !LINK_ONLY_TYPES.has(typeOrOptions)) {
        if (
          typeOrOptions === 'INT' ||
          typeOrOptions === 'FLOAT' ||
          typeOrOptions === 'STRING' ||
          typeOrOptions === 'BOOLEAN' ||
          typeOrOptions === 'COMBO'
        ) {
          specs.push({
            name,
            type: typeOrOptions,
            options: typeOrOptions === 'COMBO' ? extractComboOptionsFromSpec(rawSpec) : undefined,
            min: typeof meta.min === 'number' ? meta.min : undefined,
            max: typeof meta.max === 'number' ? meta.max : undefined,
            step: typeof meta.step === 'number' ? meta.step : undefined,
            multiline: Boolean(meta.multiline),
            hasControlAfterGenerate:
              Boolean(meta.control_after_generate) ||
              (typeOrOptions === 'INT' &&
                (name === 'seed' || name === 'noise_seed' || name === '随机种子'))
          });
        }
      }
    }
  }

  return specs;
}

function getWidgetSpecsFromObjectInfo(
  nodeType: string,
  objectInfo: Record<string, any> | null
): WidgetFieldSpec[] | null {
  return getRichWidgetSpecsFromObjectInfo(nodeType, objectInfo);
}

function getWidgetSpecsForNode(
  nodeType: string,
  objectInfo: Record<string, any> | null
): WidgetFieldSpec[] {
  const fromServer = getWidgetSpecsFromObjectInfo(nodeType, objectInfo);
  if (fromServer && fromServer.length > 0) return fromServer;
  return FALLBACK_WIDGET_SPECS[nodeType] ?? [];
}

function resolveNodeGroupTitle(node: LiteGraphNode, groups: LiteGraphGroup[]): string | undefined {
  if (!groups.length || !node.pos) return undefined;
  const x = Array.isArray(node.pos) ? Number(node.pos[0]) : Number(node.pos[0]);
  const y = Array.isArray(node.pos) ? Number(node.pos[1]) : Number(node.pos[1]);
  if (!Number.isFinite(x) || !Number.isFinite(y)) return undefined;
  for (const grp of groups) {
    if (!grp || !Array.isArray(grp.bounding) || grp.bounding.length < 4) continue;
    const [gx, gy, gw, gh] = grp.bounding;
    if (x >= gx - 20 && x <= gx + gw + 20 && y >= gy - 40 && y <= gy + gh + 20) {
      return grp.title ? String(grp.title) : undefined;
    }
  }
  return undefined;
}

function inferDynamicStage(nodeType: string, title: string, groupTitle?: string): DynamicNodeStage {
  const text = `${nodeType} ${title} ${groupTitle || ''}`.toLowerCase();
  if (/controlnet|ipadapter|pose|depth|canny|openpose|dwpose|facedetailer|detailer/.test(text)) {
    return 'control';
  }
  if (/sampler|scheduler|karras|sigmas|noise|guider|fluxguidance|cfg/.test(text)) {
    return 'sampling';
  }
  if (/loader|unet|ckpt|checkpoint|vae|clip|lora|gguf/.test(text)) {
    return 'model';
  }
  if (/prompt|text|encode|tagger|caption|wildcard|translate/.test(text)) {
    return 'prompt';
  }
  if (/upscale|scale|save|preview|compress|sharpen|color|lut|film|video/.test(text)) {
    return 'post';
  }
  if (/loadimage|loadvideo|mask|image/.test(text)) {
    return 'input';
  }
  return 'other';
}

function extractDynamicNodeFields(
  node: LiteGraphNode,
  objectInfo: Record<string, any> | null
): DynamicWidgetField[] {
  const linkedInputNames = new Set<string>();
  const widgetInputsOrder: string[] = [];
  for (const inp of node.inputs ?? []) {
    if (inp.link != null) {
      linkedInputNames.add(inp.name);
    }
    if (inp.widget?.name) {
      widgetInputsOrder.push(inp.widget.name);
    }
  }

  const richSpecs = getRichWidgetSpecsFromObjectInfo(node.type, objectInfo);
  const isObj =
    node.widgets_values != null &&
    !Array.isArray(node.widgets_values) &&
    typeof node.widgets_values === 'object';

  const fields: DynamicWidgetField[] = [];

  if (richSpecs && richSpecs.length > 0) {
    if (isObj) {
      const obj = node.widgets_values as Record<string, unknown>;
      let idx = 0;
      for (const spec of richSpecs) {
        if (linkedInputNames.has(spec.name)) continue;
        if (!(spec.name in obj)) continue;
        const raw = obj[spec.name];
        if (raw === undefined || (typeof raw === 'object' && raw !== null)) continue;
        const val = coerceWidgetValue(raw, spec.type) as string | number | boolean;
        fields.push({
          name: spec.name,
          label: spec.name,
          widgetIndex: idx++,
          valueType: spec.type,
          value: val,
          options: spec.options,
          min: spec.min,
          max: spec.max,
          step: spec.step,
          multiline: spec.multiline
        });
      }
      return fields;
    }

    const wv = Array.isArray(node.widgets_values) ? node.widgets_values : [];
    let wi = 0;
    for (const spec of richSpecs) {
      const hasLinked = linkedInputNames.has(spec.name);
      const hasSlot =
        widgetInputsOrder.includes(spec.name) || spec.type !== 'COMBO' || wv.length > 0;
      if (hasSlot && wi < wv.length) {
        const slotIndex = wi;
        const raw = wv[wi];
        wi += 1;
        if (
          spec.hasControlAfterGenerate &&
          wi < wv.length &&
          typeof wv[wi] === 'string' &&
          CONTROL_AFTER_GENERATE_VALUES.has(String(wv[wi]))
        ) {
          wi += 1;
        }
        if (!hasLinked && raw !== undefined && (typeof raw !== 'object' || raw === null)) {
          const val = coerceWidgetValue(raw, spec.type) as string | number | boolean;
          fields.push({
            name: spec.name,
            label: spec.name,
            widgetIndex: slotIndex,
            valueType: spec.type,
            value: val,
            options: spec.options,
            min: spec.min,
            max: spec.max,
            step: spec.step,
            multiline: spec.multiline
          });
        }
      }
    }
    return fields;
  }

  // Offline fallback without objectInfo
  if (isObj) {
    const obj = node.widgets_values as Record<string, unknown>;
    let idx = 0;
    for (const [k, raw] of Object.entries(obj)) {
      if (k === 'videopreview' || k === 'choose file to upload' || linkedInputNames.has(k)) {
        continue;
      }
      if (typeof raw !== 'string' && typeof raw !== 'number' && typeof raw !== 'boolean') {
        continue;
      }
      const valueType: DynamicWidgetField['valueType'] =
        typeof raw === 'boolean'
          ? 'BOOLEAN'
          : typeof raw === 'number'
            ? Number.isInteger(raw)
              ? 'INT'
              : 'FLOAT'
            : 'STRING';
      fields.push({
        name: k,
        label: k,
        widgetIndex: idx++,
        valueType,
        value: raw,
        multiline: typeof raw === 'string' && raw.length > 80
      });
    }
    return fields;
  }

  const wv = Array.isArray(node.widgets_values) ? node.widgets_values : [];
  if (widgetInputsOrder.length > 0 && wv.length > 0) {
    let wi = 0;
    for (const wName of widgetInputsOrder) {
      if (wi >= wv.length) break;
      const slotIndex = wi;
      const raw = wv[wi++];
      if (
        wi < wv.length &&
        typeof wv[wi] === 'string' &&
        CONTROL_AFTER_GENERATE_VALUES.has(String(wv[wi]))
      ) {
        wi += 1;
      }
      if (linkedInputNames.has(wName)) continue;
      if (typeof raw !== 'string' && typeof raw !== 'number' && typeof raw !== 'boolean') continue;
      const valueType: DynamicWidgetField['valueType'] =
        typeof raw === 'boolean'
          ? 'BOOLEAN'
          : typeof raw === 'number'
            ? Number.isInteger(raw)
              ? 'INT'
              : 'FLOAT'
            : 'STRING';
      fields.push({
        name: wName,
        label: wName,
        widgetIndex: slotIndex,
        valueType,
        value: raw,
        multiline: typeof raw === 'string' && raw.length > 80
      });
    }
  }
  return fields;
}

export function extractEditableControls(
  rawWorkflow: unknown,
  objectInfo: Record<string, any> | null = null
): EditableControl[] {
  const wf = flattenSubgraphs(rawWorkflow);
  const nodes = Array.isArray(wf?.nodes) ? wf.nodes : [];
  const groups = Array.isArray(wf?.groups) ? wf.groups : [];
  const controls: EditableControl[] = [];
  const samplerPositions = new Map<string, number>();

  for (const node of nodes) {
    if (!node || node.mode === 2 || node.mode === 4) continue;
    const nodeId = String(node.id);
    const title = node.title || node.type;
    const wv = Array.isArray(node.widgets_values) ? node.widgets_values : [];

    switch (node.type) {
      case 'CLIPTextEncode': {
        const hasLinkedText = Boolean(
          node.inputs?.some((inp) => inp.name === 'text' && inp.link != null)
        );
        if (hasLinkedText) break;
        const lowerTitle = title.toLowerCase();
        const isNegative =
          title.includes('负向') || title.includes('负面') || lowerTitle.includes('negative');
        controls.push({
          kind: 'prompt',
          nodeId,
          title,
          isNegative,
          text: String(wv[0] ?? ''),
          field: 'text'
        });
        break;
      }
      case 'PrimitiveStringMultiline': {
        const text = String(wv[0] ?? '');
        const isTemplate =
          (title.includes('内置') || title.includes('结构化模板')) && text.length > 80;
        controls.push({
          kind: 'prompt',
          nodeId,
          title,
          isNegative: false,
          text,
          isTemplate,
          field: 'value'
        });
        break;
      }
      case 'RandomNoise': {
        controls.push({
          kind: 'seed',
          nodeId,
          title,
          field: 'noise_seed',
          seed: Number(wv[0] ?? 0),
          controlAfterGenerate: String(wv[1] ?? 'randomize')
        });
        break;
      }
      case 'VHS_LoadVideo': {
        const obj =
          node.widgets_values && !Array.isArray(node.widgets_values)
            ? (node.widgets_values as Record<string, unknown>)
            : {};
        controls.push({
          kind: 'video',
          nodeId,
          title,
          filename: String(obj.video ?? '')
        });
        break;
      }
      case 'PrimitiveInt': {
        const lower = title.toLowerCase();
        const isFrameCount = title.includes('帧数') || lower.includes('length');
        const isDimension =
          title.includes('宽度') ||
          title.includes('高度') ||
          lower.includes('width') ||
          lower.includes('height');
        const isSteps = title.includes('步数') || lower.includes('steps');
        if (isFrameCount || isDimension || isSteps) {
          controls.push({
            kind: 'number',
            nodeId,
            title,
            field: 'value',
            value: Number(wv[0] ?? (isFrameCount ? 73 : isDimension ? 672 : 8)),
            min: isFrameCount ? 17 : isDimension ? 256 : 1,
            max: isFrameCount ? 241 : isDimension ? 1536 : 60,
            step: isFrameCount ? 4 : isDimension ? 32 : 1
          });
        }
        break;
      }
      case 'BasicScheduler': {
        if (wv.length >= 2) {
          controls.push({
            kind: 'number',
            nodeId,
            title,
            field: 'steps',
            value: Number(wv[1] ?? 8),
            min: 1,
            max: 50,
            step: 1,
            extraFields: { scheduler: String(wv[0] ?? 'simple') }
          });
        }
        break;
      }
      case 'UNETLoader': {
        controls.push({
          kind: 'model',
          nodeId,
          title,
          nodeType: node.type,
          modelName: String(wv[0] ?? ''),
          weightDtype: wv[1] != null ? String(wv[1]) : 'default',
          fieldName: 'unet_name',
          modelBucket: 'diffusion'
        });
        break;
      }
      case 'CheckpointLoaderSimple': {
        controls.push({
          kind: 'model',
          nodeId,
          title,
          nodeType: node.type,
          modelName: String(wv[0] ?? ''),
          fieldName: 'ckpt_name',
          modelBucket: 'checkpoints'
        });
        break;
      }
      case 'UnetLoaderGGUF':
      case 'UNETLoaderGGUF':
      case 'DiffusionModelLoader':
      case 'DiffusionModelLoaderKJ':
      case 'WanVideoModelLoader':
      case 'HunyuanVideoModelLoader':
      case 'HyVideoModelLoader':
      case 'LTXVLoader':
      case 'NunchakuFluxDiTLoader':
      case 'NunchakuQwenImageDiTLoader': {
        const fieldName = inferLoaderFieldName(
          node,
          DIFFUSION_LOADER_FIELD_DEFAULTS[node.type] || 'model_name'
        );
        controls.push({
          kind: 'model',
          nodeId,
          title,
          nodeType: node.type,
          modelName: String(wv[0] ?? ''),
          fieldName,
          modelBucket: 'diffusion'
        });
        break;
      }
      case 'CheckpointLoader':
      case 'CheckpointLoaderNF4':
      case 'ImageOnlyCheckpointLoader':
      case 'unCLIPCheckpointLoader':
      case 'CheckpointLoaderSimpleShared': {
        const fieldName = inferLoaderFieldName(
          node,
          CHECKPOINT_LOADER_FIELD_DEFAULTS[node.type] || 'ckpt_name'
        );
        controls.push({
          kind: 'model',
          nodeId,
          title,
          nodeType: node.type,
          modelName: String(wv[0] ?? ''),
          fieldName,
          modelBucket: 'checkpoints'
        });
        break;
      }
      case 'CLIPLoader':
      case 'CLIPLoaderGGUF': {
        controls.push({
          kind: 'model',
          nodeId,
          title,
          nodeType: node.type,
          modelName: String(wv[0] ?? ''),
          fieldName: inferLoaderFieldName(node, 'clip_name'),
          clipType: wv[1] != null ? String(wv[1]) : undefined,
          modelBucket: 'text_encoders'
        });
        break;
      }
      case 'DualCLIPLoader':
      case 'DualCLIPLoaderGGUF': {
        controls.push({
          kind: 'model',
          nodeId,
          title,
          nodeType: node.type,
          modelName: String(wv[0] ?? ''),
          fieldName: 'clip_name1',
          secondaryFieldName: 'clip_name2',
          secondaryModelName: String(wv[1] ?? ''),
          clipType: wv[2] != null ? String(wv[2]) : undefined,
          modelBucket: 'text_encoders'
        });
        break;
      }
      case 'VAELoader': {
        controls.push({
          kind: 'model',
          nodeId,
          title,
          nodeType: node.type,
          modelName: String(wv[0] ?? ''),
          fieldName: inferLoaderFieldName(node, 'vae_name'),
          modelBucket: 'vae'
        });
        break;
      }
      case 'EmptyLatentImage':
      case 'EmptyFlux2LatentImage': {
        const hasLinkedDim = Boolean(
          node.inputs?.some(
            (inp) => (inp.name === 'width' || inp.name === 'height') && inp.link != null
          )
        );
        if (!hasLinkedDim) {
          controls.push({
            kind: 'dimensions',
            nodeId,
            title,
            width: Math.max(256, Math.trunc(Number(wv[0] ?? 1024) || 1024)),
            height: Math.max(256, Math.trunc(Number(wv[1] ?? 1024) || 1024)),
            batchSize: Math.max(1, Math.trunc(Number(wv[2] ?? 1) || 1))
          });
        }
        break;
      }
      case 'ResolutionSelector': {
        const aspectOptions = extractComboOptionsFromSpec(
          objectInfo?.ResolutionSelector?.input?.required?.aspect_ratio
        );
        const megapixelOptions = extractComboOptionsFromSpec(
          objectInfo?.ResolutionSelector?.input?.required?.megapixels
        );
        controls.push({
          kind: 'resolution',
          nodeId,
          title,
          aspectRatio: String(
            resolveMatchingComboOption(wv[0] ?? '16:9 (Widescreen)', aspectOptions)
          ),
          megapixels: String(resolveMatchingComboOption(wv[1] ?? '2.0', megapixelOptions)),
          divisibleBy: String(wv[2] ?? '32'),
          aspectOptions,
          megapixelOptions
        });
        break;
      }
      case 'PrimitiveBoolean': {
        controls.push({
          kind: 'boolean',
          nodeId,
          title,
          value: parseBooleanLike(wv[0])
        });
        break;
      }
      case 'KSampler': {
        const groupTitle = resolveNodeGroupTitle(node, groups);
        const posX = Array.isArray(node.pos) ? Number(node.pos[0]) : Number(node.id);
        samplerPositions.set(nodeId, Number.isFinite(posX) ? posX : Number(node.id));
        controls.push({
          kind: 'sampler',
          nodeId,
          title,
          seed: Number(wv[0] ?? 0),
          controlAfterGenerate: String(wv[1] ?? 'randomize'),
          steps: Number(wv[2] ?? 8),
          cfg: Number(wv[3] ?? 1.0),
          samplerName: String(wv[4] ?? 'euler'),
          scheduler: String(wv[5] ?? 'simple'),
          denoise: Number(wv[6] ?? 1.0),
          groupTitle
        });
        break;
      }
      case 'Krea2ControlLoRALoader': {
        controls.push({
          kind: 'number',
          nodeId,
          title,
          field: 'strength',
          value: Number(wv[1] ?? 1.0),
          min: 0,
          max: 1.5,
          step: 0.05,
          extraFields: { control_lora_name: String(wv[0] ?? '') }
        });
        break;
      }
      case 'ImageScaleBy': {
        controls.push({
          kind: 'number',
          nodeId,
          title,
          field: 'scale_by',
          value: Number(wv[1] ?? 2.0),
          min: 1.0,
          max: 4.0,
          step: 0.1,
          extraFields: { upscale_method: String(wv[0] ?? 'lanczos') }
        });
        break;
      }
      case 'LoadImage': {
        controls.push({
          kind: 'image',
          nodeId,
          title,
          filename: String(wv[0] ?? '')
        });
        break;
      }
      case 'SaveImage': {
        controls.push({
          kind: 'save_prefix',
          nodeId,
          title,
          prefix: String(wv[0] ?? 'ComfyUI')
        });
        break;
      }
      case 'Power Lora Loader (rgthree)': {
        controls.push({
          kind: 'lora_panel',
          nodeId,
          title,
          slots: parsePowerLoraSlots(node.widgets_values),
          loaderKind: 'rgthree'
        });
        break;
      }
      case 'Lora Loader (LoraManager)': {
        controls.push({
          kind: 'lora_panel',
          nodeId,
          title,
          slots: parseLoraManagerSlots(node.widgets_values),
          loaderKind: 'lora_manager'
        });
        break;
      }
      case 'LoraLoaderModelOnly': {
        controls.push({
          kind: 'lora_single',
          nodeId,
          title,
          nodeType: 'LoraLoaderModelOnly',
          loraName: String(wv[0] ?? ''),
          strengthModel: Number(wv[1] ?? 1.0)
        });
        break;
      }
      case 'LoraLoader': {
        controls.push({
          kind: 'lora_single',
          nodeId,
          title,
          nodeType: 'LoraLoader',
          loraName: String(wv[0] ?? ''),
          strengthModel: Number(wv[1] ?? 1.0),
          strengthClip: Number(wv[2] ?? 1.0)
        });
        break;
      }
      case 'VNCCS_PoseStudio': {
        let viewWidth: number | undefined;
        let viewHeight: number | undefined;
        let poseSummary = '';
        if (typeof wv[0] === 'string' && wv[0].trim().startsWith('{')) {
          try {
            const parsed = JSON.parse(wv[0]) as {
              export?: { view_width?: number; view_height?: number };
              mesh?: { age?: number; height?: number; gender?: number };
              poses?: unknown[];
            };
            viewWidth = parsed.export?.view_width;
            viewHeight = parsed.export?.view_height;
            const parts: string[] = [];
            if (viewWidth && viewHeight) parts.push(`${viewWidth}x${viewHeight}`);
            if (parsed.mesh?.age != null) parts.push(`年龄 ${parsed.mesh.age}`);
            if (Array.isArray(parsed.poses) && parsed.poses.length > 0) {
              parts.push(`${parsed.poses.length} 组姿态`);
            }
            poseSummary = parts.join(' · ');
          } catch {
            // ignore malformed pose json
          }
        }
        controls.push({
          kind: 'pose_studio',
          nodeId,
          title,
          capturedImage: String(wv[1] ?? ''),
          viewWidth,
          viewHeight,
          poseSummary
        });
        break;
      }
      default: {
        if (SKIP_DYNAMIC_CONTROL_TYPES.has(node.type)) break;
        const fields = extractDynamicNodeFields(node, objectInfo);
        if (fields.length > 0) {
          const groupTitle = resolveNodeGroupTitle(node, groups);
          controls.push({
            kind: 'dynamic_node',
            nodeId,
            nodeType: node.type,
            title,
            groupTitle,
            stage: inferDynamicStage(node.type, title, groupTitle),
            fields
          });
        }
        break;
      }
    }
  }

  // Label multi-pass samplers in execution/canvas order (e.g. Pass 1 / Pass 2 hires fix)
  const samplers = controls.filter(
    (c): c is Extract<EditableControl, { kind: 'sampler' }> => c.kind === 'sampler'
  );
  if (samplers.length >= 2) {
    samplers
      .slice()
      .sort((a, b) => (samplerPositions.get(a.nodeId) ?? 0) - (samplerPositions.get(b.nodeId) ?? 0))
      .forEach((s, idx) => {
        if (idx === 0) {
          s.passLabel = '一采 · 基础生成';
        } else if (s.denoise < 0.99) {
          s.passLabel = '二采 · 细化重绘';
        } else {
          s.passLabel = `第 ${idx + 1} 采`;
        }
      });
  }

  const order: Record<EditableControl['kind'], number> = {
    prompt: 1,
    image: 2,
    video: 3,
    pose_studio: 4,
    resolution: 5,
    dimensions: 5,
    boolean: 6,
    model: 7,
    sampler: 8,
    seed: 9,
    number: 10,
    save_prefix: 11,
    lora_single: 12,
    lora_panel: 13,
    dynamic_node: 14
  };

  return controls.sort((a, b) => order[a.kind] - order[b.kind]);
}

function generateRandomSeed(): number {
  return Math.floor(100000000000000 + Math.random() * 899999999999999);
}

export function compileLiteGraphToApiPrompt(
  rawWorkflow: unknown,
  objectInfo: Record<string, any> | null,
  overrides?: WorkflowOverrides,
  options?: {
    skipMissingLoras?: boolean;
    skippedLorasOut?: string[];
  }
): ApiPrompt {
  const wf = flattenSubgraphs(rawWorkflow);
  const nodes = Array.isArray(wf?.nodes) ? wf.nodes : [];
  const links = Array.isArray(wf?.links) ? wf.links : [];

  const nodeMap = new Map<number, LiteGraphNode>();
  for (const n of nodes) {
    nodeMap.set(n.id, n);
  }

  const linkMap = new Map<number, [number, number, number, number, number, string]>();
  for (const l of links) {
    if (Array.isArray(l) && l.length >= 5) {
      linkMap.set(l[0], l);
    }
  }

  const resolveUpstreamLink = (
    linkId: number | null | undefined,
    visited = new Set<number>()
  ): [string, number] | null => {
    if (linkId == null) return null;
    if (visited.has(linkId)) return null;
    visited.add(linkId);

    const link = linkMap.get(linkId);
    if (!link) return null;

    const [, originId, originSlot, , , linkType] = link;
    const originNode = nodeMap.get(originId);
    if (!originNode) return null;

    if (originNode.mode === 2) {
      return null;
    }

    if (originNode.type === 'Reroute' || originNode.mode === 4) {
      const originInputs = Array.isArray(originNode.inputs) ? originNode.inputs : [];
      const sameType = originInputs.find((inp) => inp.link != null && inp.type === linkType);
      const fallback = originInputs.find((inp) => inp.link != null);
      const chosen = sameType ?? fallback;
      if (!chosen || chosen.link == null) return null;
      return resolveUpstreamLink(chosen.link, visited);
    }

    return [String(originId), originSlot];
  };

  const apiPrompt: ApiPrompt = {};
  const loraComboOptions =
    extractComboOptionsFromSpec(objectInfo?.LoraLoader?.input?.required?.lora_name) ??
    extractComboOptionsFromSpec(objectInfo?.LoraLoaderModelOnly?.input?.required?.lora_name) ??
    [];
  const virtualLinkRemap = new Map<string, [string, number] | null>();
  const virtualScalarRemap = new Map<string, unknown>();
  const loraLoaderActiveCount = new Map<string, number>();

  for (const node of nodes) {
    if (!node || UI_ONLY_NODE_TYPES.has(node.type)) continue;
    if (node.mode === 2 || node.mode === 4) continue;
    if (node.type === 'Reroute') continue;

    const nodeIdStr = String(node.id);
    const inputs: Record<string, unknown> = {};
    const nodeInputs = Array.isArray(node.inputs) ? node.inputs : [];
    const inputByName = new Map(nodeInputs.map((inp) => [inp.name, inp]));

    if (node.type === 'Power Lora Loader (rgthree)') {
      const modelLink = resolveUpstreamLink(inputByName.get('model')?.link);
      const clipLink = resolveUpstreamLink(inputByName.get('clip')?.link);
      const slots = overrides?.loraPanels?.[nodeIdStr] ?? parsePowerLoraSlots(node.widgets_values);
      const activeSlots = slots.filter((s) => {
        if (!s.on || !String(s.lora || '').trim()) return false;
        if (options?.skipMissingLoras && loraComboOptions.length > 0) {
          const hit = matchModelFilename(String(s.lora), loraComboOptions).matched;
          if (!hit) {
            options.skippedLorasOut?.push(String(s.lora));
            return false;
          }
        }
        return true;
      });
      loraLoaderActiveCount.set(nodeIdStr, activeSlots.length);

      if (activeSlots.length === 0) {
        virtualLinkRemap.set(`${nodeIdStr}:0`, modelLink);
        virtualLinkRemap.set(`${nodeIdStr}:1`, clipLink);
      } else {
        let curModel = modelLink;
        let curClip = clipLink;
        activeSlots.forEach((slot, idx) => {
          const synthId = `${nodeIdStr}__lora_${idx}`;
          const resolvedName = matchModelFilename(String(slot.lora), loraComboOptions).matched ?? String(slot.lora);
          if (curClip) {
            const lInputs: Record<string, unknown> = {
              lora_name: resolvedName,
              strength_model: Number(slot.strength),
              strength_clip: Number(slot.strengthTwo ?? slot.strength)
            };
            if (curModel) lInputs.model = curModel;
            lInputs.clip = curClip;
            apiPrompt[synthId] = {
              class_type: 'LoraLoader',
              inputs: lInputs,
              _meta: { title: `${node.title || 'LoRA'} #${idx + 1}` }
            };
            curModel = [synthId, 0];
            curClip = [synthId, 1];
          } else {
            const lInputs: Record<string, unknown> = {
              lora_name: resolvedName,
              strength_model: Number(slot.strength)
            };
            if (curModel) lInputs.model = curModel;
            apiPrompt[synthId] = {
              class_type: 'LoraLoaderModelOnly',
              inputs: lInputs,
              _meta: { title: `${node.title || 'LoRA'} #${idx + 1}` }
            };
            curModel = [synthId, 0];
          }
        });
        virtualLinkRemap.set(`${nodeIdStr}:0`, curModel);
        virtualLinkRemap.set(`${nodeIdStr}:1`, curClip);
      }
      continue;
    }

    if (node.type === 'Lora Loader (LoraManager)') {
      const stackLink = resolveUpstreamLink(inputByName.get('lora_stack')?.link);
      const modelLink = resolveUpstreamLink(inputByName.get('model')?.link);
      const clipLink = resolveUpstreamLink(inputByName.get('clip')?.link);
      const slots = overrides?.loraPanels?.[nodeIdStr] ?? parseLoraManagerSlots(node.widgets_values);

      if (!stackLink) {
        const activeSlots = slots.filter((s) => {
          if (!s.on || !String(s.lora || '').trim()) return false;
          if (options?.skipMissingLoras && loraComboOptions.length > 0) {
            const hit = matchModelFilename(String(s.lora), loraComboOptions).matched;
            if (!hit) {
              options.skippedLorasOut?.push(String(s.lora));
              return false;
            }
          }
          return true;
        });
        loraLoaderActiveCount.set(nodeIdStr, activeSlots.length);

        if (activeSlots.length === 0) {
          virtualLinkRemap.set(`${nodeIdStr}:0`, modelLink);
          virtualLinkRemap.set(`${nodeIdStr}:1`, clipLink);
          virtualScalarRemap.set(`${nodeIdStr}:2`, '');
          virtualScalarRemap.set(`${nodeIdStr}:3`, '');
        } else {
          let curModel = modelLink;
          let curClip = clipLink;
          activeSlots.forEach((slot, idx) => {
            const synthId = `${nodeIdStr}__lora_${idx}`;
            const resolvedName = matchModelFilename(String(slot.lora), loraComboOptions).matched ?? String(slot.lora);
            if (curClip) {
              const lInputs: Record<string, unknown> = {
                lora_name: resolvedName,
                strength_model: Number(slot.strength),
                strength_clip: Number(slot.strengthTwo ?? slot.strength)
              };
              if (curModel) lInputs.model = curModel;
              lInputs.clip = curClip;
              apiPrompt[synthId] = {
                class_type: 'LoraLoader',
                inputs: lInputs,
                _meta: { title: `${node.title || 'LoRA'} #${idx + 1}` }
              };
              curModel = [synthId, 0];
              curClip = [synthId, 1];
            } else {
              const lInputs: Record<string, unknown> = {
                lora_name: resolvedName,
                strength_model: Number(slot.strength)
              };
              if (curModel) lInputs.model = curModel;
              apiPrompt[synthId] = {
                class_type: 'LoraLoaderModelOnly',
                inputs: lInputs,
                _meta: { title: `${node.title || 'LoRA'} #${idx + 1}` }
              };
              curModel = [synthId, 0];
            }
          });
          virtualLinkRemap.set(`${nodeIdStr}:0`, curModel);
          virtualLinkRemap.set(`${nodeIdStr}:1`, curClip);
          virtualScalarRemap.set(`${nodeIdStr}:2`, '');
          virtualScalarRemap.set(`${nodeIdStr}:3`, activeSlots.map((s) => s.lora).join(', '));
        }
        continue;
      }

      if (modelLink) inputs.model = modelLink;
      if (clipLink) inputs.clip = clipLink;
      inputs.lora_stack = stackLink;
      inputs.text = formatLoraManagerText(slots);
      inputs.loras = {
        __value__: slots.map((s) => ({
          name: s.lora,
          strength: Number(s.strength),
          active: Boolean(s.on),
          expanded: false,
          clipStrength: Number(s.strengthTwo ?? s.strength),
          selected: false,
          locked: false
        }))
      };

      apiPrompt[nodeIdStr] = {
        class_type: node.type,
        inputs,
        _meta: { title: node.title || node.type }
      };
      continue;
    }

    if (node.type === 'TriggerWord Toggle (LoraManager)') {
      const upstreamTriggerLink = resolveUpstreamLink(inputByName.get('trigger_words')?.link);
      const upstreamNodeId = upstreamTriggerLink?.[0];
      const loweredUpstream = upstreamNodeId ? loraLoaderActiveCount.has(upstreamNodeId) : false;
      if (loweredUpstream || !objectInfo || !(node.type in objectInfo)) {
        const activeCount = upstreamNodeId ? loraLoaderActiveCount.get(upstreamNodeId) : undefined;
        let triggerText = '';
        if (activeCount !== 0 && Array.isArray(node.widgets_values)) {
          const entries = Array.isArray(node.widgets_values[3])
            ? (node.widgets_values[3] as Array<Record<string, any>>)
            : [];
          const picked: string[] = [];
          for (const g of entries) {
            if (!g || g.active === false) continue;
            if (Array.isArray(g.items) && g.items.length > 0) {
              for (const sub of g.items) {
                if (sub && sub.active && sub.text) {
                  picked.push(String(sub.text).trim());
                }
              }
            } else if (g.text) {
              picked.push(String(g.text).trim());
            }
          }
          triggerText = picked.filter(Boolean).join(', ');
        }
        virtualScalarRemap.set(`${nodeIdStr}:0`, triggerText);
        continue;
      }
    }

    if (
      (node.type === 'XB_SageAttentionAccelerator' || node.type === 'XB_UNetBlockSwap') &&
      (!objectInfo || !(node.type in objectInfo))
    ) {
      const modelInput =
        inputByName.get('model') ??
        inputByName.get('unet_model') ??
        nodeInputs.find((inp) => inp.link != null);
      const modelLink = resolveUpstreamLink(modelInput?.link);
      virtualLinkRemap.set(`${nodeIdStr}:0`, modelLink);
      continue;
    }

    if (node.type === 'XB_ROCmVAEDecode' && (!objectInfo || !(node.type in objectInfo))) {
      const samplesLink = resolveUpstreamLink(inputByName.get('samples')?.link);
      const vaeLink = resolveUpstreamLink(inputByName.get('vae')?.link);
      const wv = Array.isArray(node.widgets_values) ? node.widgets_values : [];
      const ov = overrides?.[nodeIdStr] || {};
      const rawTile = Number(ov.tile ?? wv[0] ?? 512);
      const rawOverlap = Number(ov.overlap ?? wv[1] ?? 64);
      const tileSize = Number.isFinite(rawTile) && rawTile >= 64 ? Math.trunc(rawTile) : 512;
      const overlap = Number.isFinite(rawOverlap) && rawOverlap >= 0 ? Math.trunc(rawOverlap) : 64;
      const decodeInputs: Record<string, unknown> = {
        tile_size: tileSize,
        overlap: Math.min(overlap, Math.floor(tileSize / 4)),
        temporal_size: 64,
        temporal_overlap: 8
      };
      if (samplesLink) decodeInputs.samples = samplesLink;
      if (vaeLink) decodeInputs.vae = vaeLink;
      apiPrompt[nodeIdStr] = {
        class_type: 'VAEDecodeTiled',
        inputs: decodeInputs,
        _meta: { title: `${node.title || 'XB_ROCmVAEDecode'} (自动降级为原生 VAEDecodeTiled)` }
      };
      continue;
    }

    if (node.type === 'XB_ImageParamsMaster' && (!objectInfo || !(node.type in objectInfo))) {
      const wv = Array.isArray(node.widgets_values) ? node.widgets_values : [];
      const ov = overrides?.[nodeIdStr] || {};
      const width = Math.max(64, Math.trunc(Number(ov.width ?? wv[1] ?? 1024) || 1024));
      const height = Math.max(64, Math.trunc(Number(ov.height ?? wv[2] ?? 1024) || 1024));
      const batchSize = Math.max(1, Math.trunc(Number(ov.batch_size ?? wv[3] ?? 1) || 1));
      const strengthFloat = Number(ov.strength_float ?? wv[4] ?? 1.0);
      const strengthInt = Math.trunc(Number(ov.strength_int ?? wv[5] ?? 1));
      virtualScalarRemap.set(`${nodeIdStr}:0`, width);
      virtualScalarRemap.set(`${nodeIdStr}:1`, height);
      virtualScalarRemap.set(`${nodeIdStr}:2`, batchSize);
      virtualScalarRemap.set(`${nodeIdStr}:3`, Number.isFinite(strengthFloat) ? strengthFloat : 1.0);
      virtualScalarRemap.set(`${nodeIdStr}:4`, Number.isFinite(strengthInt) ? strengthInt : 1);
      virtualScalarRemap.set(`${nodeIdStr}:5`, Math.max(width, height));
      continue;
    }

    let widgetSpecs = getWidgetSpecsForNode(node.type, objectInfo);
    if (widgetSpecs.length === 0 && nodeInputs.length > 0 && Array.isArray(node.widgets_values)) {
      widgetSpecs = nodeInputs
        .filter((inp) => Boolean(inp.widget?.name))
        .map((inp) => {
          const t = String(inp.type || 'STRING').toUpperCase();
          const specType: WidgetFieldSpec['type'] =
            t === 'INT' || t === 'FLOAT' || t === 'BOOLEAN' || t === 'COMBO' ? t : 'STRING';
          const name = inp.widget!.name;
          return {
            name,
            type: specType,
            hasControlAfterGenerate:
              specType === 'INT' &&
              (name === 'seed' || name === 'noise_seed' || name === '随机种子')
          };
        });
    }
    const isObjectWidgets =
      node.widgets_values != null &&
      !Array.isArray(node.widgets_values) &&
      typeof node.widgets_values === 'object';

    if (isObjectWidgets) {
      const objWv = node.widgets_values as Record<string, unknown>;
      if (widgetSpecs.length > 0) {
        for (const spec of widgetSpecs) {
          const connectedInput = inputByName.get(spec.name);
          if (connectedInput && connectedInput.link != null) {
            const resolved = resolveUpstreamLink(connectedInput.link);
            if (resolved) {
              inputs[spec.name] = resolved;
              continue;
            }
          }
          if (spec.name in objWv && objWv[spec.name] !== undefined) {
            inputs[spec.name] = coerceWidgetValue(objWv[spec.name], spec.type);
          }
        }
      } else {
        for (const [k, v] of Object.entries(objWv)) {
          if (k === 'videopreview' || k === 'choose file to upload') continue;
          if (v !== undefined && (typeof v !== 'object' || v === null)) {
            inputs[k] = v;
          }
        }
      }
    } else {
      const wv = Array.isArray(node.widgets_values) ? node.widgets_values : [];
      let wi = 0;

      for (const spec of widgetSpecs) {
        const connectedInput = inputByName.get(spec.name);
        const hasWidgetSlot =
          Boolean(connectedInput?.widget) || connectedInput == null || spec.type !== 'COMBO' || wv.length > 0;

        let rawVal: unknown = undefined;
        if (hasWidgetSlot && wi < wv.length) {
          rawVal = wv[wi];
          wi += 1;

          if (
            spec.hasControlAfterGenerate &&
            wi < wv.length &&
            typeof wv[wi] === 'string' &&
            CONTROL_AFTER_GENERATE_VALUES.has(String(wv[wi]))
          ) {
            wi += 1;
          }
        }

        if (connectedInput && connectedInput.link != null) {
          const resolved = resolveUpstreamLink(connectedInput.link);
          if (resolved) {
            inputs[spec.name] = resolved;
            continue;
          }
        }

        if (rawVal !== undefined) {
          inputs[spec.name] = coerceWidgetValue(rawVal, spec.type);
        }
      }
    }

    for (const inp of nodeInputs) {
      if (inp.name in inputs) continue;
      if (inp.link != null) {
        const resolved = resolveUpstreamLink(inp.link);
        if (resolved) {
          inputs[inp.name] = resolved;
        }
      }
    }

    if (node.type === 'TriggerWord Toggle (LoraManager)' && Array.isArray(node.widgets_values)) {
      if (Array.isArray(node.widgets_values[3])) {
        inputs.toggle_trigger_words = { __value__: node.widgets_values[3] };
      }
    }

    const nodeOverrides = overrides?.[nodeIdStr];
    if (nodeOverrides && typeof nodeOverrides === 'object') {
      for (const [k, v] of Object.entries(nodeOverrides)) {
        if (k === 'control_after_generate') continue;
        if ((k === 'seed' || k === 'noise_seed') && Number(v) === -1) {
          inputs[k] = generateRandomSeed();
        } else {
          inputs[k] = v;
        }
      }
    }

    if (
      options?.skipMissingLoras &&
      loraComboOptions.length > 0 &&
      (node.type === 'LoraLoader' || node.type === 'LoraLoaderModelOnly')
    ) {
      const effectiveLora = String(inputs.lora_name ?? '');
      if (!effectiveLora || !matchModelFilename(effectiveLora, loraComboOptions).matched) {
        if (effectiveLora) {
          options.skippedLorasOut?.push(effectiveLora);
        }
        const modelLink = resolveUpstreamLink(inputByName.get('model')?.link);
        const clipLink = resolveUpstreamLink(inputByName.get('clip')?.link);
        virtualLinkRemap.set(`${nodeIdStr}:0`, modelLink);
        if (node.type === 'LoraLoader') {
          virtualLinkRemap.set(`${nodeIdStr}:1`, clipLink);
        }
        continue;
      }
    }

    const nodeSchema = objectInfo?.[node.type]?.input;
    if (nodeSchema && typeof nodeSchema === 'object') {
      if (nodeSchema.required && typeof nodeSchema.required === 'object') {
        for (const [k, rawSpec] of Object.entries<any>(nodeSchema.required)) {
          if (inputs[k] !== undefined) continue;
          if (inputByName.get(k)?.link != null) continue;
          if (!Array.isArray(rawSpec) || rawSpec.length === 0) continue;
          const first = rawSpec[0];
          const meta = (rawSpec[1] && typeof rawSpec[1] === 'object' ? rawSpec[1] : {}) as Record<string, unknown>;
          if (typeof first === 'string' && LINK_ONLY_TYPES.has(first)) continue;
          const comboOpts = extractComboOptionsFromSpec(rawSpec);
          if (comboOpts && comboOpts.length > 0) {
            inputs[k] = meta.default !== undefined ? meta.default : comboOpts[0];
          } else if (meta.default !== undefined) {
            inputs[k] = meta.default;
          }
        }
      }
      for (const [k, v] of Object.entries(inputs)) {
        if (Array.isArray(v)) continue;
        const rawSpec = nodeSchema.required?.[k] ?? nodeSchema.optional?.[k];
        const comboOpts = extractComboOptionsFromSpec(rawSpec);
        if (comboOpts && comboOpts.length > 0) {
          const resolved = resolveMatchingComboOption(v, comboOpts);
          if (typeof resolved === 'string' && comboOpts.includes(resolved)) {
            inputs[k] = resolved;
          } else {
            const looksLikeFileCombo =
              /(?:name|model|ckpt|unet|vae|clip|lora|control|image|video|audio|path|file)/i.test(k) ||
              comboOpts.some(
                (opt) =>
                  MODEL_FILE_EXT_RE.test(opt) ||
                  /\.(png|jpe?g|webp|mp4|mov|mkv|webm|wav|mp3)$/i.test(opt)
              );
            if (!looksLikeFileCombo) {
              const meta = (
                rawSpec?.[1] && typeof rawSpec[1] === 'object' ? rawSpec[1] : {}
              ) as Record<string, unknown>;
              const defVal = meta.default != null ? String(meta.default) : '';
              inputs[k] = defVal && comboOpts.includes(defVal) ? defVal : comboOpts[0];
            } else {
              inputs[k] = resolved;
            }
          }
        }
      }
    }

    for (const [k, v] of Object.entries(inputs)) {
      if (typeof v === 'string') {
        let nextStr = v.includes('%') ? expandComfyDatePlaceholders(v) : v;
        if (k === 'filename_prefix') {
          nextStr = nextStr
            .replace(/[:*?"<>|]/g, '-')
            .split(/[\\/]+/)
            .map((seg) => seg.trim().replace(/[\s.]+$/, ''))
            .filter(Boolean)
            .join('/');
        }
        inputs[k] = nextStr;
      }
    }

    apiPrompt[nodeIdStr] = {
      class_type: node.type,
      inputs,
      _meta: { title: node.title || node.type }
    };
  }

  // Rewrite virtual links/scalars left by lowered third-party LoRA & TriggerWord nodes
  if (virtualLinkRemap.size > 0 || virtualScalarRemap.size > 0) {
    for (const nodeEntry of Object.values(apiPrompt)) {
      for (const [k, v] of Object.entries(nodeEntry.inputs)) {
        if (!Array.isArray(v) || v.length !== 2) continue;
        let curRef: [string, number] | null = [String(v[0]), Number(v[1])];
        let hasResolvedScalar = false;
        let resolvedScalar: unknown = undefined;

        for (let hop = 0; hop < 32 && curRef; hop += 1) {
          const mapKey: string = `${curRef[0]}:${curRef[1]}`;
          if (virtualScalarRemap.has(mapKey)) {
            resolvedScalar = virtualScalarRemap.get(mapKey);
            hasResolvedScalar = true;
            curRef = null;
            break;
          }
          const remapped = virtualLinkRemap.get(mapKey);
          if (remapped !== undefined) {
            curRef = remapped;
            continue;
          }
          break;
        }

        if (hasResolvedScalar) {
          nodeEntry.inputs[k] = resolvedScalar;
        } else if (curRef === null) {
          delete nodeEntry.inputs[k];
        } else {
          nodeEntry.inputs[k] = curRef;
        }
      }
    }
  }

  return apiPrompt;
}

export function applyOverridesToLiteGraph(rawWorkflow: unknown, overrides: WorkflowOverrides): unknown {
  const clone = flattenSubgraphs(rawWorkflow);
  if (!Array.isArray(clone.nodes)) return clone;

  for (const node of clone.nodes) {
    const nodeId = String(node.id);
    if (node.type === 'Power Lora Loader (rgthree)' && overrides.loraPanels?.[nodeId]) {
      const slots = overrides.loraPanels[nodeId];
      node.widgets_values = [
        null,
        ...slots.map((s) => ({
          on: s.on,
          lora: s.lora,
          strength: s.strength,
          strengthTwo: s.strengthTwo
        })),
        null,
        ''
      ];
      continue;
    }

    if (node.type === 'Lora Loader (LoraManager)' && overrides.loraPanels?.[nodeId]) {
      const slots = overrides.loraPanels[nodeId];
      const existingMeta =
        Array.isArray(node.widgets_values) &&
        node.widgets_values[0] &&
        typeof node.widgets_values[0] === 'object' &&
        !Array.isArray(node.widgets_values[0])
          ? node.widgets_values[0]
          : { version: 1, textWidgetName: 'text' };
      node.widgets_values = [
        existingMeta,
        formatLoraManagerText(slots),
        slots.map((s) => ({
          name: s.lora,
          strength: Number(s.strength),
          active: Boolean(s.on),
          expanded: false,
          clipStrength: Number(s.strengthTwo ?? s.strength),
          selected: false,
          locked: false
        }))
      ];
      continue;
    }

    const ov = overrides[nodeId];
    if (!ov) continue;

    if (
      node.type === 'VHS_LoadVideo' &&
      node.widgets_values &&
      !Array.isArray(node.widgets_values) &&
      typeof node.widgets_values === 'object'
    ) {
      if (ov.video !== undefined) {
        (node.widgets_values as Record<string, unknown>).video = String(ov.video);
      }
      continue;
    }

    if (!Array.isArray(node.widgets_values)) continue;

    switch (node.type) {
      case 'CLIPTextEncode':
        if (ov.text !== undefined) node.widgets_values[0] = ov.text;
        break;
      case 'PrimitiveStringMultiline':
        if (ov.value !== undefined) node.widgets_values[0] = ov.value;
        break;
      case 'PrimitiveInt':
        if (ov.value !== undefined) node.widgets_values[0] = Number(ov.value);
        break;
      case 'RandomNoise':
        if (ov.noise_seed !== undefined && Number(ov.noise_seed) >= 0) {
          node.widgets_values[0] = Number(ov.noise_seed);
        }
        break;
      case 'BasicScheduler':
        if (ov.steps !== undefined) node.widgets_values[1] = Number(ov.steps);
        break;
      case 'UNETLoader':
        if (ov.unet_name !== undefined) node.widgets_values[0] = ov.unet_name;
        if (ov.weight_dtype !== undefined) node.widgets_values[1] = ov.weight_dtype;
        break;
      case 'CheckpointLoaderSimple':
        if (ov.ckpt_name !== undefined) node.widgets_values[0] = ov.ckpt_name;
        break;
      case 'UnetLoaderGGUF':
      case 'UNETLoaderGGUF':
      case 'DiffusionModelLoader':
      case 'DiffusionModelLoaderKJ':
      case 'WanVideoModelLoader':
      case 'HunyuanVideoModelLoader':
      case 'HyVideoModelLoader':
      case 'LTXVLoader':
      case 'NunchakuFluxDiTLoader':
      case 'NunchakuQwenImageDiTLoader':
      case 'CheckpointLoader':
      case 'CheckpointLoaderNF4':
      case 'ImageOnlyCheckpointLoader':
      case 'unCLIPCheckpointLoader':
      case 'CheckpointLoaderSimpleShared': {
        const fname = inferLoaderFieldName(
          node,
          DIFFUSION_LOADER_FIELD_DEFAULTS[node.type] ||
            CHECKPOINT_LOADER_FIELD_DEFAULTS[node.type] ||
            'model_name'
        );
        const nextVal = ov[fname] ?? ov.unet_name ?? ov.ckpt_name ?? ov.model_name ?? ov.model;
        if (nextVal !== undefined) node.widgets_values[0] = nextVal;
        break;
      }
      case 'CLIPLoader':
      case 'CLIPLoaderGGUF':
        if (ov.clip_name !== undefined) node.widgets_values[0] = ov.clip_name;
        if (ov.type !== undefined) node.widgets_values[1] = ov.type;
        if (ov.device !== undefined) node.widgets_values[2] = ov.device;
        break;
      case 'DualCLIPLoader':
      case 'DualCLIPLoaderGGUF':
        if (ov.clip_name1 !== undefined) node.widgets_values[0] = ov.clip_name1;
        if (ov.clip_name2 !== undefined) node.widgets_values[1] = ov.clip_name2;
        if (ov.type !== undefined) node.widgets_values[2] = ov.type;
        break;
      case 'VAELoader':
        if (ov.vae_name !== undefined) node.widgets_values[0] = ov.vae_name;
        break;
      case 'EmptyLatentImage':
      case 'EmptyFlux2LatentImage':
        if (ov.width !== undefined) node.widgets_values[0] = Number(ov.width);
        if (ov.height !== undefined) node.widgets_values[1] = Number(ov.height);
        if (ov.batch_size !== undefined) node.widgets_values[2] = Number(ov.batch_size);
        break;
      case 'LoraLoaderModelOnly':
        if (ov.lora_name !== undefined) node.widgets_values[0] = String(ov.lora_name);
        if (ov.strength_model !== undefined) node.widgets_values[1] = Number(ov.strength_model);
        break;
      case 'LoraLoader':
        if (ov.lora_name !== undefined) node.widgets_values[0] = String(ov.lora_name);
        if (ov.strength_model !== undefined) node.widgets_values[1] = Number(ov.strength_model);
        if (ov.strength_clip !== undefined) node.widgets_values[2] = Number(ov.strength_clip);
        break;
      case 'ResolutionSelector':
        if (ov.aspect_ratio !== undefined) node.widgets_values[0] = ov.aspect_ratio;
        if (ov.megapixels !== undefined) node.widgets_values[1] = ov.megapixels;
        if (ov.divisible_by !== undefined) node.widgets_values[2] = ov.divisible_by;
        break;
      case 'PrimitiveBoolean':
        if (ov.value !== undefined) node.widgets_values[0] = Boolean(ov.value);
        break;
      case 'KSampler':
        if (ov.seed !== undefined && Number(ov.seed) >= 0) node.widgets_values[0] = Number(ov.seed);
        if (ov.steps !== undefined) node.widgets_values[2] = Number(ov.steps);
        if (ov.cfg !== undefined) node.widgets_values[3] = Number(ov.cfg);
        if (ov.sampler_name !== undefined) node.widgets_values[4] = String(ov.sampler_name);
        if (ov.scheduler !== undefined) node.widgets_values[5] = String(ov.scheduler);
        if (ov.denoise !== undefined) node.widgets_values[6] = Number(ov.denoise);
        break;
      case 'Krea2ControlLoRALoader':
        if (ov.strength !== undefined) node.widgets_values[1] = Number(ov.strength);
        break;
      case 'ImageScaleBy':
        if (ov.scale_by !== undefined) node.widgets_values[1] = Number(ov.scale_by);
        break;
      case 'LoadImage':
        if (ov.image !== undefined) node.widgets_values[0] = String(ov.image);
        break;
      case 'SaveImage':
        if (ov.filename_prefix !== undefined) node.widgets_values[0] = String(ov.filename_prefix);
        break;
      case 'VNCCS_PoseStudio':
        if (ov.captured_image !== undefined) node.widgets_values[1] = String(ov.captured_image);
        break;
      default: {
        const widgetInputs = (node.inputs ?? [])
          .map((inp) => inp.widget?.name)
          .filter((n): n is string => Boolean(n));
        if (widgetInputs.length > 0) {
          let wi = 0;
          for (const wName of widgetInputs) {
            if (wi >= node.widgets_values.length) break;
            if (wName in ov && ov[wName] !== undefined) {
              node.widgets_values[wi] = ov[wName];
            }
            wi += 1;
            if (
              wi < node.widgets_values.length &&
              typeof node.widgets_values[wi] === 'string' &&
              CONTROL_AFTER_GENERATE_VALUES.has(String(node.widgets_values[wi]))
            ) {
              wi += 1;
            }
          }
        }
        break;
      }
    }
  }

  return clone;
}

export function extractWorkflowModelDeps(
  rawWorkflow: unknown,
  overrides?: WorkflowOverrides
): WorkflowModelDep[] {
  const wf = flattenSubgraphs(rawWorkflow);
  const nodes = Array.isArray(wf?.nodes) ? wf.nodes : [];
  const deps: WorkflowModelDep[] = [];
  const seen = new Set<string>();

  const pushDep = (
    node: LiteGraphNode,
    category: ModelCategory,
    filename: string,
    active = true
  ) => {
    const clean = filename.trim();
    if (!clean) return;
    const key = `${category}::${clean}`;
    if (seen.has(key)) return;
    seen.add(key);
    deps.push({
      nodeId: String(node.id),
      nodeTitle: node.title || node.type,
      nodeType: node.type,
      category,
      filename: clean,
      active
    });
  };

  for (const node of nodes) {
    if (!node) continue;
    const nodeIdStr = String(node.id);
    const isMutedOrBypassed = node.mode === 2 || node.mode === 4;
    const wv = Array.isArray(node.widgets_values) ? node.widgets_values : [];
    const ov = overrides?.[nodeIdStr];

    if (node.type in DIFFUSION_LOADER_FIELD_DEFAULTS) {
      const fieldName = inferLoaderFieldName(node, DIFFUSION_LOADER_FIELD_DEFAULTS[node.type]);
      const chosen = String(
        ov?.[fieldName] ?? ov?.unet_name ?? ov?.model_name ?? ov?.model ?? wv[0] ?? ''
      );
      if (chosen) pushDep(node, 'diffusion', chosen, !isMutedOrBypassed);
      continue;
    }

    if (node.type in CHECKPOINT_LOADER_FIELD_DEFAULTS) {
      const fieldName = inferLoaderFieldName(node, CHECKPOINT_LOADER_FIELD_DEFAULTS[node.type]);
      const chosen = String(ov?.[fieldName] ?? ov?.ckpt_name ?? ov?.model_name ?? wv[0] ?? '');
      if (chosen) pushDep(node, 'checkpoints', chosen, !isMutedOrBypassed);
      continue;
    }

    switch (node.type) {
      case 'CLIPLoader':
      case 'CLIPLoaderGGUF': {
        const chosen = String(ov?.clip_name ?? wv[0] ?? '');
        if (chosen) pushDep(node, 'text_encoders', chosen, !isMutedOrBypassed);
        break;
      }
      case 'DualCLIPLoader':
      case 'DualCLIPLoaderGGUF':
      case 'TripleCLIPLoader':
      case 'QuadrupleCLIPLoader': {
        for (let i = 0; i < 4; i += 1) {
          const val = String(ov?.[`clip_name${i + 1}`] ?? wv[i] ?? '').trim();
          if (val && MODEL_FILE_EXT_RE.test(val)) {
            pushDep(node, 'text_encoders', val, !isMutedOrBypassed);
          }
        }
        break;
      }
      case 'VAELoader': {
        const chosen = String(ov?.vae_name ?? wv[0] ?? '');
        if (chosen) pushDep(node, 'vae', chosen, !isMutedOrBypassed);
        break;
      }
      case 'LoraLoaderModelOnly':
      case 'LoraLoader': {
        const chosen = String(ov?.lora_name ?? wv[0] ?? '');
        const strModel = Number(ov?.strength_model ?? wv[1] ?? 1);
        const strClip = node.type === 'LoraLoader' ? Number(ov?.strength_clip ?? wv[2] ?? 1) : 0;
        const activeWeight = strModel > 0 || strClip > 0;
        if (chosen) pushDep(node, 'loras', chosen, !isMutedOrBypassed && activeWeight);
        break;
      }
      case 'ControlNetLoader':
      case 'Krea2ControlLoRALoader': {
        const chosen = String(ov?.control_net_name ?? ov?.control_lora_name ?? wv[0] ?? '');
        if (chosen) pushDep(node, 'controlnet', chosen, !isMutedOrBypassed);
        break;
      }
      case 'FrameInterpolationModelLoader':
      case 'UpscaleModelLoader': {
        const chosen = String(ov?.model_name ?? wv[0] ?? '');
        if (chosen) pushDep(node, 'upscale', chosen, !isMutedOrBypassed);
        break;
      }
      case 'Power Lora Loader (rgthree)': {
        const slots = overrides?.loraPanels?.[nodeIdStr] ?? parsePowerLoraSlots(node.widgets_values);
        for (const s of slots) {
          if (s.on && s.lora) {
            pushDep(node, 'loras', s.lora, !isMutedOrBypassed);
          }
        }
        break;
      }
      case 'Lora Loader (LoraManager)': {
        const slots = overrides?.loraPanels?.[nodeIdStr] ?? parseLoraManagerSlots(node.widgets_values);
        for (const s of slots) {
          if (s.on && s.lora) {
            pushDep(node, 'loras', s.lora, !isMutedOrBypassed);
          }
        }
        break;
      }
      default:
        break;
    }
  }

  return deps;
}

export function detectWorkflowBaseModel(
  rawWorkflow: unknown,
  fallbackTitle?: string,
  customRules?: BaseModelRule[]
): { baseModel: string; defaultModelFile: string; family: string } {
  const deps = extractWorkflowModelDeps(rawWorkflow);
  const activeModels = deps.filter(
    (d) => d.active && (d.category === 'diffusion' || d.category === 'checkpoints')
  );
  const nonSeedvrActive = activeModels.filter((d) => !/seedvr2/i.test(d.filename));
  const primaryModel =
    nonSeedvrActive[0] ||
    activeModels[0] ||
    deps.find((d) => d.category === 'diffusion' || d.category === 'checkpoints') ||
    null;

  const defaultModelFile = primaryModel?.filename || '';
  if (defaultModelFile) {
    const classified = classifyBaseModelName(defaultModelFile, customRules);
    if (classified.baseModel !== '未分类') {
      return {
        baseModel: classified.baseModel,
        defaultModelFile,
        family: mapBaseModelToFamily(classified.baseModel)
      };
    }
    const cleanFallback = extractCleanModelFallbackName(defaultModelFile);
    return {
      baseModel: cleanFallback,
      defaultModelFile,
      family: mapBaseModelToFamily(cleanFallback)
    };
  }

  const encoderHint = deps.find((d) => d.category === 'text_encoders')?.filename || '';
  const hintText = [encoderHint, fallbackTitle || ''].filter(Boolean).join(' ');
  const fromHint = classifyBaseModelName(hintText, customRules);
  return {
    baseModel: fromHint.baseModel,
    defaultModelFile: '',
    family: mapBaseModelToFamily(fromHint.baseModel)
  };
}

export function inferWorkflowTaskCategory(
  rawWorkflow: unknown,
  fallbackTitle?: string
): WorkflowCategory {
  const wf = flattenSubgraphs(rawWorkflow);
  const nodes = Array.isArray(wf?.nodes) ? wf.nodes : [];
  const activeNodes = nodes.filter((n) => n && n.mode !== 2 && n.mode !== 4);
  const titleText = String(fallbackTitle || '').toLowerCase();

  if (titleText.includes('换人') || titleText.includes('换背景')) return 'replace';
  if (titleText.includes('双图编辑') || titleText.includes('图像编辑')) return 'edit';

  const hasVideoNode = activeNodes.some((n) =>
    /VHS_LoadVideo|VHS_VideoCombine|SaveVideo|CreateVideo|GetVideoComponents|WanVideo|HunyuanVideo|HyVideo|LTXV/i.test(
      n.type
    )
  );
  if (hasVideoNode || titleText.includes('视频')) {
    return 'video';
  }

  if (titleText.includes('编辑')) return 'edit';

  const hasActiveLoadImage = activeNodes.some((n) => n.type === 'LoadImage');
  if (hasActiveLoadImage || titleText.includes('超分') || titleText.includes('图生图')) {
    return 'img2img';
  }

  return 'txt2img';
}

const WIN_ABS_PATH_RE = /[A-Za-z]:\\[^\r\n"'`]+/g;

function scrubPathStrings(value: unknown, counter: { count: number }): unknown {
  if (typeof value === 'string') {
    if (WIN_ABS_PATH_RE.test(value)) {
      WIN_ABS_PATH_RE.lastIndex = 0;
      return value.replace(WIN_ABS_PATH_RE, (matched) => {
        counter.count += 1;
        const parts = matched.split(/[\\/]+/).filter(Boolean);
        return parts.length > 0 ? parts[parts.length - 1] : 'sanitized_path';
      });
    }
    return value;
  }
  if (Array.isArray(value)) {
    return value.map((item) => scrubPathStrings(item, counter));
  }
  if (value && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value)) {
      out[k] = scrubPathStrings(v, counter);
    }
    return out;
  }
  return value;
}

export function sanitizeWorkflowForPublic(
  rawWorkflow: unknown,
  privateLoraNames: string[] = []
): { sanitizedWorkflow: unknown; report: SanitizeReport } {
  const clone = JSON.parse(JSON.stringify(rawWorkflow)) as LiteGraphWorkflow;
  const privateSet = new Set(privateLoraNames.map((n) => n.trim().toLowerCase()).filter(Boolean));
  const removedPrivateLoras: string[] = [];
  const warnings: string[] = [];
  const pathCounter = { count: 0 };

  if (Array.isArray(clone.nodes)) {
    for (const node of clone.nodes) {
      if (!node) continue;

      if (node.type === 'Power Lora Loader (rgthree)' && Array.isArray(node.widgets_values)) {
        const nextValues: unknown[] = [];
        for (const item of node.widgets_values) {
          if (
            item &&
            typeof item === 'object' &&
            !Array.isArray(item) &&
            'lora' in item &&
            typeof (item as Record<string, unknown>).lora === 'string'
          ) {
            const loraName = String((item as Record<string, unknown>).lora).trim();
            if (privateSet.has(loraName.toLowerCase())) {
              removedPrivateLoras.push(loraName);
              continue;
            }
          }
          nextValues.push(item);
        }
        node.widgets_values = nextValues;
      }

      if (node.type === 'LoadImage' && Array.isArray(node.widgets_values) && node.widgets_values[0]) {
        const img = String(node.widgets_values[0]);
        if (!img.toLowerCase().startsWith('example.')) {
          warnings.push(`节点 #${node.id} (${node.title || 'LoadImage'}) 引用了本地图片 "${img}"，公开分发前建议重置为 example.png`);
        }
      }

      if (
        node.type === 'VHS_LoadVideo' &&
        node.widgets_values &&
        !Array.isArray(node.widgets_values) &&
        typeof node.widgets_values === 'object'
      ) {
        const vid = String((node.widgets_values as Record<string, unknown>).video ?? '');
        if (vid && !vid.toLowerCase().startsWith('example.')) {
          warnings.push(`节点 #${node.id} (${node.title || 'VHS_LoadVideo'}) 引用了本地视频 "${vid}"，公开分发前建议重置为 example.mp4`);
        }
      }

      if (node.type === 'PrimitiveBoolean' && Array.isArray(node.widgets_values) && node.widgets_values[0] === true) {
        const t = node.title || '';
        if (t.includes('骨骼') || t.includes('控姿') || t.includes('Depth')) {
          warnings.push(`开关 "${t}" 当前为开启状态，确认是否应默认关闭后再公开`);
        }
      }
    }
  }

  const sanitizedWorkflow = scrubPathStrings(clone, pathCounter);
  const deps = extractWorkflowModelDeps(sanitizedWorkflow);

  const categoryLabels: Record<ModelCategory, string> = {
    diffusion: '主模型 (diffusion_models / unet)',
    checkpoints: '融合大模型 (checkpoints)',
    loras: 'LoRA 模型 (loras)',
    text_encoders: '文本编码器 (text_encoders / clip)',
    vae: 'VAE 模型 (vae)',
    controlnet: 'ControlNet / 控姿模型',
    upscale: '超分 / 插帧模型',
    other: '其他模型'
  };

  const grouped = new Map<ModelCategory, WorkflowModelDep[]>();
  for (const dep of deps) {
    if (!dep.active) continue;
    const list = grouped.get(dep.category) || [];
    list.push(dep);
    grouped.set(dep.category, list);
  }

  const mdLines: string[] = ['# 工作流模型依赖清单', ''];
  if (grouped.size === 0) {
    mdLines.push('当前工作流未检测到激活的模型节点。');
  } else {
    for (const [cat, list] of grouped.entries()) {
      mdLines.push(`## ${categoryLabels[cat]}`);
      for (const item of list) {
        mdLines.push(`- \`${item.filename}\` （节点: ${item.nodeTitle}）`);
      }
      mdLines.push('');
    }
  }

  return {
    sanitizedWorkflow,
    report: {
      removedPrivateLoras,
      scrubbedPathCount: pathCounter.count,
      warnings,
      modelChecklistMarkdown: mdLines.join('\n')
    }
  };
}
