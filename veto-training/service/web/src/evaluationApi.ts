import { readActionResponse } from './api';

export type Split = 'train' | 'validation' | 'test';
export type BuiltinJudgeKind = 'exact' | 'contains' | 'json' | 'calls';
export type JudgeKind = BuiltinJudgeKind | 'python';
export type BuiltinJudge = {
  kind: BuiltinJudgeKind; trim: boolean; ignoreCase: boolean; ordered: boolean; requireCompletion: boolean;
  receiptPrefix: string;
};
export type PythonJudge = {
  kind: 'python'; source: string; apiVersion: 1; runtime: 'cpython-wasi-3.13'; receiptPrefix: string;
};
export type ComparisonItem = {
  value: string | null; error: string | null; outcome: string | null; targetIndex?: number;
};
export type TrialCall = ComparisonItem & {name: string; arguments: string};
export type JudgeTrial = {
  matched: boolean; automaticPassed: boolean; unmet: string[]; expected: number; expectedKeys: string[];
  hit: number; calls: TrialCall[]; items?: ComparisonItem[]; compared?: boolean; reason?: string;
};
export type ToolMode = 'none' | 'dataset' | 'custom';
export type EvaluationPlan = {
  id: string; revision: number; name: string; dataset: string; datasetRevision: number; split: Split; saveDetails: boolean;
  renderer: { system: string; template: string; numberLines: boolean; rules: Record<string, unknown> };
  tools: { mode: ToolMode; definitions: unknown[] };
  judge: BuiltinJudge | PythonJudge;
};
export type EvaluationDataset = {
  id: string; name: string; revision: number; format: 'instruction' | 'native_tools';
  counts: Record<Split, number>;
};
export type EvaluationCatalog = {
  plans: EvaluationPlan[]; datasets: EvaluationDataset[]; presets: EvaluationPlan[];
  reports: { reportId: string; model: string; name: string; rows: number }[];
};
export type NativeMessage = { role?: string; content?: unknown; [key: string]: unknown };
export type ReferenceOutput = {
  targetMessages: NativeMessage[] | null;
  referenceCalls?: unknown[];
  referenceError?: string;
  targetsReconstructed?: boolean;
};
export type EvaluationPreview = ReferenceOutput & {
  total: number; messages: NativeMessage[];
  tools: unknown[]; expectedValues: string[]; source: string; trial?: JudgeTrial;
};

export const savedDetailsNote = '输入、标注和模型输出会以明文保存在本机。';
export const temporaryDetailsNote = '逐条详情只保留在内存中，直到下一次评测成功完成或服务重启。磁盘仍会保留得分、方案和复核记录。';

export const splitNames: Record<Split, string> = { train: '训练集', validation: '验证集', test: '测试集' };
export const judgeNames: Record<JudgeKind, string> = {
  exact: '文本完全匹配', contains: '文本包含标注', json: 'JSON 等值', calls: '工具调用匹配', python: 'Python Special Judge',
};
export const toolNames: Record<ToolMode, string> = { none: '不提供工具', dataset: '使用数据集工具', custom: '自定义工具' };

export function defaultPlan(dataset?: EvaluationDataset): EvaluationPlan & {judge: BuiltinJudge} {
  const split = dataset?.counts.test ? 'test' : dataset?.counts.validation ? 'validation' : dataset?.counts.train ? 'train' : 'test';
  return {
    id: '', revision: 0, name: '', dataset: dataset?.id ?? '', datasetRevision: dataset?.revision ?? 0, split, saveDetails: false,
    renderer: { system: '', template: '{{input}}', numberLines: false, rules: {} },
    tools: { mode: 'none', definitions: [] },
    judge: { kind: 'exact', trim: true, ignoreCase: false, ordered: true, requireCompletion: false,
      receiptPrefix: 'ref_' },
  };
}

export async function evaluationGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, { signal: signal ?? AbortSignal.timeout(12_000), cache: 'no-store' });
  return readActionResponse(response, '读取失败，请重试。');
}
