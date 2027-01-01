import type { EvaluationPlan, JudgeKind } from './evaluationApi';

export type Comparison = 'text' | 'calls' | 'python' | 'archive';
export type Unmet = 'completion' | 'historical';
type Toggle = 'trim' | 'ignoreCase' | 'ordered' | 'requireCompletion';
type Rule = { comparison: Comparison; explanation: string; options: Exclude<Toggle, 'requireCompletion'>[] };

export const completionRule = '最后一轮须以 stop 结束且没有工具调用。';

export const rules = {
  exact: {comparison: 'text', explanation: '比较最终回复和标注文本。', options: ['trim', 'ignoreCase']},
  contains: {comparison: 'text', explanation: '最终回复需包含标注文本。标注为空时，回复也须为空。', options: ['trim', 'ignoreCase']},
  json: {comparison: 'text', explanation: '比较解析后的 JSON。对象键序不限，数组顺序必须一致。', options: []},
  calls: {
    comparison: 'calls', options: ['ordered'],
    explanation: '逐次比较工具名和 JSON 参数。每种调用的次数须与标注一致。',
  },
  python: {
    comparison: 'python', options: [],
    explanation: '脚本在沙箱中运行。导入文件须为 UTF-8 编码，最大 64,000 字节。',
  },
} satisfies Record<JudgeKind, Rule>;

export const toggles: Record<Toggle, string> = {
  trim: '忽略首尾空白',
  ignoreCase: '忽略大小写',
  ordered: '调用顺序也要一致',
  requireCompletion: '通过时必须正常结束',
};

export function replayEnabled(plan: EvaluationPlan) {
  return plan.tools.mode !== 'none';
}

export type ArchiveRules = {kind: 'archive'; requireCompletion: boolean};

export function effectiveJudge(judge: EvaluationPlan['judge'] | ArchiveRules) {
  if (judge.kind === 'python') {
    const {kind, source, runtime, apiVersion} = judge;
    return {kind, parameters: {source, runtime, apiVersion}};
  }
  const {kind, requireCompletion} = judge;
  const parameters: Record<string, unknown> = {requireCompletion};
  if (kind !== 'archive') {
    for (const key of rules[kind].options) parameters[key] = judge[key];
  }
  return {kind, parameters};
}

const callErrors: Record<string, string> = {schema: '格式错误', range: '超出范围', invalid: '未通过自定义校验'};
const callOutcomes: Record<string, string> = {hit: '已命中', extra: '多余结果', duplicate: '重复结果', invalid: '无效结果'};

export function callError(error: string) {
  return callErrors[error] ?? error;
}

export function callOutcome(outcome: string) {
  return callOutcomes[outcome] ?? outcome;
}
