// Extracted from Neko Workbench src/shared/types.ts (v1.2.5, commit 76424ef11d99110d3fead2c27d10c7f18521f0fe), MIT License.
// Only the declarations used by workflowCompiler.ts / baseModelClassifier.ts are kept; their content is unchanged.

export type WorkflowCategory = 'txt2img' | 'img2img' | 'edit' | 'replace' | 'video' | 'moss';

export interface BaseModelRule {
  id: string;
  name: string;
  keywords: string[];
  enabled?: boolean;
}

export interface PowerLoraSlot {
  index: number;
  on: boolean;
  lora: string;
  strength: number;
  strengthTwo: number | null;
}

export type EditableControl =
  | {
      kind: 'prompt';
      nodeId: string;
      title: string;
      isNegative: boolean;
      text: string;
      isTemplate?: boolean;
      field?: 'text' | 'value';
    }
  | {
      kind: 'seed';
      nodeId: string;
      title: string;
      field: 'noise_seed' | 'seed';
      seed: number;
      controlAfterGenerate: string;
    }
  | {
      kind: 'video';
      nodeId: string;
      title: string;
      filename: string;
    }
  | {
      kind: 'model';
      nodeId: string;
      title: string;
      nodeType: string;
      modelName: string;
      weightDtype?: string;
      fieldName?: string;
      modelBucket?: 'diffusion' | 'checkpoints' | 'text_encoders' | 'vae';
      secondaryFieldName?: string;
      secondaryModelName?: string;
      clipType?: string;
    }
  | {
      kind: 'dimensions';
      nodeId: string;
      title: string;
      width: number;
      height: number;
      batchSize: number;
    }
  | {
      kind: 'resolution';
      nodeId: string;
      title: string;
      aspectRatio: string;
      megapixels: string;
      divisibleBy: string;
      aspectOptions?: string[];
      megapixelOptions?: string[];
    }
  | {
      kind: 'sampler';
      nodeId: string;
      title: string;
      seed: number;
      controlAfterGenerate: string;
      steps: number;
      cfg: number;
      samplerName: string;
      scheduler: string;
      denoise: number;
      passLabel?: string;
      groupTitle?: string;
    }
  | {
      kind: 'boolean';
      nodeId: string;
      title: string;
      value: boolean;
    }
  | {
      kind: 'number';
      nodeId: string;
      title: string;
      field: string;
      value: number;
      min: number;
      max: number;
      step: number;
      extraFields?: Record<string, string>;
    }
  | {
      kind: 'image';
      nodeId: string;
      title: string;
      filename: string;
    }
  | {
      kind: 'save_prefix';
      nodeId: string;
      title: string;
      prefix: string;
    }
  | {
      kind: 'lora_panel';
      nodeId: string;
      title: string;
      slots: PowerLoraSlot[];
      loaderKind?: 'rgthree' | 'lora_manager';
    }
  | {
      kind: 'lora_single';
      nodeId: string;
      title: string;
      nodeType: 'LoraLoader' | 'LoraLoaderModelOnly';
      loraName: string;
      strengthModel: number;
      strengthClip?: number;
    }
  | {
      kind: 'pose_studio';
      nodeId: string;
      title: string;
      capturedImage: string;
      viewWidth?: number;
      viewHeight?: number;
      poseSummary?: string;
    }
  | {
      kind: 'dynamic_node';
      nodeId: string;
      nodeType: string;
      title: string;
      groupTitle?: string;
      stage: DynamicNodeStage;
      fields: DynamicWidgetField[];
    };

export type DynamicNodeStage =
  | 'input'
  | 'prompt'
  | 'model'
  | 'sampling'
  | 'control'
  | 'post'
  | 'other';

export interface DynamicWidgetField {
  name: string;
  label: string;
  widgetIndex: number;
  valueType: 'COMBO' | 'INT' | 'FLOAT' | 'BOOLEAN' | 'STRING';
  value: string | number | boolean;
  options?: string[];
  min?: number;
  max?: number;
  step?: number;
  multiline?: boolean;
}

export interface WorkflowOverrides {
  loraPanels?: Record<string, PowerLoraSlot[]>;
  [nodeId: string]: Record<string, any> | undefined;
}

export type ModelCategory =
  | 'diffusion'
  | 'checkpoints'
  | 'loras'
  | 'text_encoders'
  | 'vae'
  | 'controlnet'
  | 'upscale'
  | 'other';

export interface WorkflowModelDep {
  nodeId: string;
  nodeTitle: string;
  nodeType: string;
  category: ModelCategory;
  filename: string;
  active: boolean;
}

export interface SanitizeReport {
  removedPrivateLoras: string[];
  scrubbedPathCount: number;
  warnings: string[];
  modelChecklistMarkdown: string;
}
