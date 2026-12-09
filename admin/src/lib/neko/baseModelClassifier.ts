// Extracted from Neko Workbench src/core/baseModelClassifier.ts (v1.2.5, commit 76424ef11d99110d3fead2c27d10c7f18521f0fe), MIT License.
// Modification: import specifier points to ./types.ts. No logic changes.
import type { BaseModelRule, WorkflowCategory } from './types.ts';

export const BUILTIN_BASE_MODEL_LABELS: string[] = [
  'Krea2 / Kroma',
  'MOSS',
  'Anima',
  'FLUX',
  'Qwen-Image',
  'Z-Image',
  'SDXL',
  'Illustrious',
  'Pony',
  'NoobAI',
  'SD3.5',
  'SD1.5',
  'MiniMax H3',
  'Wan',
  'LTX-Video',
  'Hunyuan',
  'CogVideoX',
  'HiDream',
  'Chroma',
  'AuraFlow',
  'Lumina',
  'Kolors',
  'SeedVR2'
];

const BUILTIN_PATTERNS: Array<{ label: string; pattern: RegExp }> = [
  { label: 'Anima', pattern: /\banima\b|anima[-_\s]?(?:base|2\.?9|v\d|turbo|preview)/i },
  { label: 'Krea2 / Kroma', pattern: /krea[-_\s]?2|krea2|\bkrea\b|kroma/i },
  { label: 'MOSS', pattern: /\bmoss\b|moss[-_]?image|moss25d/i },
  { label: 'MiniMax H3', pattern: /minimax[-_\s]?h3|\bh3[-_](?:fl2v|hybrid|ref2va|edit|flex)|pika_h3/i },
  { label: 'Qwen-Image', pattern: /qwen[-_\s]?image|qwen2\.?1|qwen21|qwen3\.?5.*(?:i2i|t2i)|qwen[-_\s]?vl/i },
  { label: 'Z-Image', pattern: /z[-_\s]?image|zimage/i },
  { label: 'FLUX', pattern: /\bflux\b|flux\.?1|flux\.?2|flux2|klein|schnell|kontext/i },
  { label: 'Illustrious', pattern: /illustrious|ilxl|\bil[-_]/i },
  { label: 'NoobAI', pattern: /noobai|\bnoob[-_\s]?xl|\bvpred/i },
  { label: 'Pony', pattern: /\bpony\b|ponydiffusion|pdxl/i },
  { label: 'SD3.5', pattern: /sd3\.?5|sd3_|stable[-_\s]?diffusion[-_\s]?3/i },
  { label: 'SDXL', pattern: /sdxl|sd[-_]?xl|_xl\b|xl_/i },
  { label: 'SD1.5', pattern: /sd1\.?5|sd15|v1[-_.]5/i },
  { label: 'Wan', pattern: /\bwan2|\bwan[-_.]?2|wan21|wan22|wan[-_]?video/i },
  { label: 'LTX-Video', pattern: /\bltx\b|ltxv|ltx[-_]?video|ltx[-_]?2/i },
  { label: 'Hunyuan', pattern: /hunyuan|hyvideo/i },
  { label: 'CogVideoX', pattern: /cogvideo/i },
  { label: 'HiDream', pattern: /hidream/i },
  { label: 'Chroma', pattern: /\bchroma\b/i },
  { label: 'AuraFlow', pattern: /auraflow/i },
  { label: 'Lumina', pattern: /lumina/i },
  { label: 'Kolors', pattern: /kolors/i },
  { label: 'SeedVR2', pattern: /seedvr2/i }
];

export function matchCustomBaseModelRule(
  haystack: string,
  customRules?: BaseModelRule[]
): BaseModelRule | null {
  if (!haystack || !Array.isArray(customRules) || customRules.length === 0) return null;
  const lowerHaystack = haystack.toLowerCase();
  for (const rule of customRules) {
    if (!rule || rule.enabled === false) continue;
    const ruleName = String(rule.name || '').trim();
    if (!ruleName || !Array.isArray(rule.keywords)) continue;
    for (const rawKw of rule.keywords) {
      const kw = String(rawKw || '').trim();
      if (!kw) continue;
      if (kw.startsWith('/') && kw.lastIndexOf('/') > 0) {
        const lastSlash = kw.lastIndexOf('/');
        const body = kw.slice(1, lastSlash);
        const rawFlags = kw.slice(lastSlash + 1);
        const flags = rawFlags.includes('i') ? rawFlags : `${rawFlags}i`;
        try {
          if (new RegExp(body, flags).test(haystack)) {
            return rule;
          }
        } catch {
          if (lowerHaystack.includes(kw.toLowerCase())) {
            return rule;
          }
        }
      } else if (lowerHaystack.includes(kw.toLowerCase())) {
        return rule;
      }
    }
  }
  return null;
}

export function classifyBaseModelName(
  text: string,
  customRules?: BaseModelRule[]
): { baseModel: string; matchedRuleName?: string } {
  const cleanText = String(text || '').trim();
  if (!cleanText) return { baseModel: '未分类' };

  const customHit = matchCustomBaseModelRule(cleanText, customRules);
  if (customHit) {
    return { baseModel: customHit.name.trim(), matchedRuleName: customHit.name.trim() };
  }

  for (const item of BUILTIN_PATTERNS) {
    if (item.pattern.test(cleanText)) {
      return { baseModel: item.label };
    }
  }

  return { baseModel: '未分类' };
}

export function extractCleanModelFallbackName(filename: string): string {
  const base = String(filename || '').split(/[\\/]/).pop() || String(filename || '');
  const noExt = base.replace(/\.(safetensors|ckpt|pt|pth|bin|gguf|onnx|sft)$/i, '');
  const stripped = noExt.replace(
    /(?:[_-](?:fp8|fp16|bf16|int8|int4|e4m3fn|e5m2|convrot|scaled|comfyui|turbo|base|pruned|emaonly|v\d+(?:\.\d+)?|q[2-8]_[a-z0-9_]+|nf4))+$/i,
    ''
  );
  const cleaned = (stripped || noExt).replace(/[_-]+/g, ' ').replace(/\s+/g, ' ').trim();
  if (!cleaned) return '未分类';
  return cleaned.length > 22 ? cleaned.slice(0, 22).trim() : cleaned;
}

export function mapBaseModelToFamily(baseModel: string): string {
  const clean = String(baseModel || '').trim();
  if (!clean || clean === '未分类') return 'generic';
  if (clean === 'Krea2 / Kroma') return 'krea2';
  if (clean === 'MOSS') return 'moss';
  if (clean === 'MiniMax H3') return 'h3';
  return clean
    .toLowerCase()
    .replace(/[^a-z0-9\u4e00-\u9fa5]+/g, '-')
    .replace(/^-+|-+$/g, '') || 'generic';
}

export function inferModelFamilyKey(filenameOrLabel: string): string {
  const clean = String(filenameOrLabel || '').trim();
  if (!clean) return 'unknown';
  const low = clean.toLowerCase();
  if (/krea[-_\s]?2|krea2|\bkrea\b|kroma/i.test(low)) return 'krea2';
  if (/\bmoss\b|moss[-_]?image|moss25d/i.test(low)) return 'moss';
  if (/\banima\b|anima[-_\s]?(?:base|2\.?9|v\d|turbo|preview)/i.test(low)) return 'anima';
  if (/\bflux\b|flux\.?1|flux\.?2|flux2|klein|schnell|kontext/i.test(low)) return 'flux';
  if (/qwen[-_\s]?image|qwen2\.?1|qwen21|qwen[-_\s]?vl/i.test(low)) return 'qwen';
  if (/z[-_\s]?image|zimage/i.test(low)) return 'zimage';
  if (/illustrious|ilxl|\bil[-_]|noobai|\bnoob[-_\s]?xl|\bvpred|\bpony\b|ponydiffusion|pdxl|sdxl|sd[-_]?xl|_xl\b|xl_/i.test(low)) {
    return 'sdxl';
  }
  if (/sd3\.?5|sd3_|stable[-_\s]?diffusion[-_\s]?3/i.test(low)) return 'sd35';
  if (/sd1\.?5|sd15|v1[-_.]5/i.test(low)) return 'sd15';
  if (/\bwan2|\bwan[-_.]?2|wan21|wan22|wan[-_]?video/i.test(low)) return 'wan';
  if (/\bltx\b|ltxv|ltx[-_]?video|ltx[-_]?2/i.test(low)) return 'ltx';
  if (/hunyuan|hyvideo/i.test(low)) return 'hunyuan';
  if (/seedvr2/i.test(low)) return 'seedvr2';
  if (/minimax[-_\s]?h3|\bh3[-_]/i.test(low)) return 'h3';
  return 'unknown';
}

export function areModelFamiliesCompatible(a: string, b: string): boolean {
  const ka = inferModelFamilyKey(a);
  const kb = inferModelFamilyKey(b);
  if (ka === 'unknown' || kb === 'unknown') return true;
  return ka === kb;
}

export function getTaskCategoryShortLabel(category: WorkflowCategory): string {
  switch (category) {
    case 'img2img':
      return '图生图';
    case 'edit':
      return '图像编辑';
    case 'replace':
      return '替换';
    case 'video':
      return '视频';
    case 'txt2img':
    case 'moss':
    default:
      return '文生图';
  }
}
