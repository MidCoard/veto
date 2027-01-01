import { afterEach, expect, it, vi } from 'vitest';
import { defineComponent, nextTick, ref, shallowRef } from 'vue';
import { cleanup, fireEvent, render, screen, waitFor, within } from './test-utils';
import EvaluationPage from './EvaluationPage';
import type { EvaluationCatalog } from './recordFixtures';
import { defaultPlan, type EvaluationDataset, type EvaluationPlan, type PythonJudge } from './evaluationApi';
import { selectionReportResponse } from './selectionReportFixture';
import { fixtureState, mockRecords, type FixtureSnapshot } from './recordFixtures';

type Asset = FixtureSnapshot['assets'][number];
const candidate: Asset = {
  id: 'registered-local', kind: 'model', name: 'Registered Model', path: 'D:/models/candidate.gguf',
  format: 'gguf', available: true, trainable: false, bytes: null, tasks: [], runs: [],
};
const initialSnapshot: FixtureSnapshot = {
  revision: 7, csrf: 'test-csrf', busy: false, stopping: false, backendUrl: '', profiles: [], runs: [],
  assets: [], templates: [],
};
const dataset: EvaluationDataset = {
  id: 'labelled-input', name: 'Text fixtures', revision: 5, format: 'instruction',
  counts: {train: 1, validation: 2, test: 4},
};
const plan = {...defaultPlan(dataset), id: 'text-plan', revision: 3, name: 'Text comparison'};
const pythonJudge: PythonJudge = {kind: 'python', source: 'from veto_judge import Result\n\ndef judge(case):\n    return Result.pass_()\n',
  apiVersion: 1, runtime: 'cpython-wasi-3.13', receiptPrefix: 'ref_'};

function report(model: string, hash = '1') {
  return {
    status: 'completed', judge: 'secret-selection-v1', reportId: hash.repeat(64), judgeRevision: 0, model,
    modelSha256: hash.repeat(64), datasetSha256: '3'.repeat(64),
    archiveRules: {kind: 'archive', requireCompletion: false},
    cases: [{matched: true, automaticPassed: true, unmet: [] as string[], expected: 0, calls: 0, hit: 0, extra: 0, duplicate: 0, invalid: 0,
      completed: true, rangeErrors: 0, checkErrors: 0, passed: true}],
  };
}

function renderEvaluation(initial: Partial<FixtureSnapshot> = {}, savedReport: object = {status: 'missing'},
  configuration: Partial<EvaluationCatalog> = {}) {
  const snapshot = shallowRef({...initialSnapshot, ...initial});
  const disabled = ref(false);
  const onRefresh = vi.fn(async () => {});
  const latestReport = shallowRef(savedReport);
  const catalog = shallowRef<EvaluationCatalog>({plans: [plan], datasets: [dataset], reports: [], ...configuration});
  mockRecords(() => snapshot.value, () => ({...catalog.value,
    latestReportId: (latestReport.value as {reportId?: string}).reportId}));
  const request = vi.fn(async (url: string, options?: RequestInit) => {
    if (options?.method === 'POST') return Response.json({accepted: true});
    if (url.split('?')[0] === '/api/selection-report') return Response.json(selectionReportResponse(latestReport.value, url));
    throw new Error(`Unexpected request ${url}`);
  });
  vi.stubGlobal('fetch', request);
  const Page = defineComponent(() => () =>
    <EvaluationPage snapshot={fixtureState(snapshot.value)} disabled={disabled.value} onRefresh={onRefresh}/>);
  render(<Page/>);
  return {snapshot, disabled, onRefresh, latestReport, request, catalog};
}

async function selectOption(label: string, name: string | RegExp) {
  const selector = await screen.findByRole('combobox', {name: label});
  await waitFor(() => expect(selector).toBeEnabled());
  await fireEvent.keyDown(selector, {key: 'ArrowDown'});
  await fireEvent.click(await screen.findByRole('option', {name}));
  await waitFor(()=>expect(screen.queryByRole('listbox')).not.toBeInTheDocument());
}

const selectModel = (name: string) => selectOption('评测模型', new RegExp(name));

const payload = (options?: RequestInit) => JSON.parse(String(options?.body));

async function expandJson(dialog: ReturnType<typeof within>, title: string) {
  const summary = dialog.getByLabelText(title, {selector: 'summary'});
  await fireEvent.click(summary);
  const container = summary.closest('details');
  if (container) await fireEvent(container, new Event('toggle'));
  const region = await dialog.findByRole('region', {name: title});
  return JSON.parse(region.textContent ?? '');
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('links to model registration until a GGUF is available, independent of its display name', async () => {
  const assets: Asset[] = [
    {...candidate, available: false},
    {...candidate, id: 'other', name: 'Available But Not GGUF', format: 'huggingface'},
    {...candidate, id: 'dataset', name: 'Dataset', kind: 'dataset'},
  ];
  const {snapshot, request} = renderEvaluation({assets});
  expect(await screen.findByRole('link', {name: '模型'})).toHaveAttribute('href', '/?page=models');
  expect(screen.queryByRole('combobox', {name: '评测模型'})).not.toBeInTheDocument();

  snapshot.value = {...snapshot.value, revision: 8, assets: [{...candidate, name: 'Renamed Model'}, ...assets.slice(1)]};
  expect(await screen.findByRole('button', {name: '开始评测'})).toBeDisabled();
  await selectModel('Renamed Model');
  expect(screen.getByRole('button', {name: '开始评测'})).toBeEnabled();
  expect(request.mock.calls.every(([, options]) => options?.method !== 'POST')).toBe(true);
});

it('previews an edited text plan and saves the draft with its data revision and new fields', async () => {
  const { request, catalog } = renderEvaluation({assets: [candidate]}, {status: 'missing'}, {plans: []});
  const original = request.getMockImplementation()!;
  const name = 'Review announcements';
  const template = 'Check the announcement below:\n{{input}}';
  const source = 'Updated service hours';
  const expectedValue = 'hours';
  request.mockImplementation((url, options) => {
    if (url === '/api/evaluation/preview') return Promise.resolve(Response.json({
      total: 2, messages: [{role: 'user', content: `Check the announcement below:\n${source}`}], tools: [],
      targetMessages: [{role: "assistant", content: expectedValue}], expectedValues: [expectedValue], source,
    }));
    if (url === '/api/evaluation/save') {
      const updated = {...payload(options).plan, id: 'announcements', revision: 1};
      catalog.value = {...catalog.value, plans: [updated]};
      return Promise.resolve(Response.json(updated));
    }
    return original(url, options);
  });

  const create = await screen.findByRole('button', {name: '新建方案'});
  await waitFor(() => expect(create).toBeEnabled());
  await fireEvent.click(create);
  const dialog = within(screen.getByRole('dialog', {name: '新建评测方案'}));
  const store = dialog.getByRole('checkbox', {name: '保存逐条详情'});
  expect(store).not.toBeChecked();
  await fireEvent.input(dialog.getByRole('textbox', {name: '方案名称'}), {target: {value: name}});
  await selectOption('数据划分', '验证集 2 条');
  await selectOption('判题方式', '文本包含标注');
  await fireEvent.input(dialog.getByRole('textbox', {name: '用户消息模板'}), {target: {value: template}});
  await fireEvent.click(dialog.getByRole('checkbox', {name: '通过时必须正常结束'}));
  await fireEvent.click(store);
  await fireEvent.input(dialog.getByRole('textbox', {name: '样本序号'}), {target: {value: '2'}});
  await fireEvent.click(dialog.getByRole('button', {name: '生成预览'}));
  expect(await dialog.findByRole('heading', {name: '发送给模型的消息'})).toBeVisible();
  expect(dialog.getByRole('region', {name: '消息 1'})).toHaveTextContent(source);
  expect(dialog.getByRole('region', {name: '参考消息 1'})).toHaveTextContent(expectedValue);
  expect(dialog.queryByText('判题标注', {selector: 'summary'})).toBeNull();
  expect(dialog.getAllByText(expectedValue)).toHaveLength(1);
  const preview = request.mock.calls.find(([url]) => url === '/api/evaluation/preview');
  expect(payload(preview?.[1])).toMatchObject({row: 2, plan: {
    id: '', revision: 0, name, dataset: dataset.id, datasetRevision: 5, split: 'validation', saveDetails: true,
    renderer: {template}, judge: {kind: 'contains', requireCompletion: true},
  }});
  expect(request.mock.calls.some(([url]) => url === '/api/evaluation/start')).toBe(false);
  await fireEvent.click(dialog.getByRole('button', {name: '保存方案'}));
  expect(await dialog.findByText('已保存第 1 版。')).toBeVisible();
  const save = request.mock.calls.find(([url]) => url === '/api/evaluation/save');
  expect(payload(save?.[1])).toEqual({revision: 7, confirmed: true, plan: payload(preview?.[1]).plan});
  await fireEvent.click(dialog.getByRole('button', {name: '关闭'}));
  expect(screen.getByRole('combobox', {name: '已保存的方案'})).toHaveTextContent('Review announcements 第 1 版');
});

it('preserves a saved plan’s exact multiline template and prefixes through preview and validates custom JSON before sending', async () => {
  const saved = {
    ...plan, name: 'Find inventory entries', saveDetails: true,
    renderer: {system: 'Scan inventory', template: 'Item list:\n{{input}}\n', numberLines: true, rules: {systemVariables: {tone: {default: 'brief', lines: {}}}}},
    tools: {mode: 'custom' as const, definitions: [{type: 'function', function: {name: 'pick_item', description: '', parameters: {type: 'object'}}}]},
    judge: {...pythonJudge, receiptPrefix: 'sim_'},
  };
  const {request} = renderEvaluation({}, {status: 'missing'}, {plans: [saved]});
  await fireEvent.click(await screen.findByRole('button', {name: '编辑方案'}));
  const dialog = within(screen.getByRole('dialog', {name: '编辑评测方案'}));
  const store = dialog.getByRole('checkbox', {name: '保存逐条详情'});
  expect(store).toBeChecked();
  await fireEvent.click(store);
  expect(dialog.getByRole('textbox', {name: '用户消息模板'})).toHaveValue(saved.renderer.template);
  await fireEvent.click(dialog.getByText('高级渲染规则', {selector: 'summary'}));
  const rendererRules = dialog.getByRole('textbox', {name: '渲染规则（JSON）'});
  expect(JSON.parse((rendererRules as HTMLTextAreaElement).value)).toEqual(saved.renderer.rules);
  expect(dialog.queryByText('标记同一行的多个赋值字段')).toBeNull();
  await fireEvent.input(rendererRules, {target: {value: '[]'}});
  await fireEvent.click(dialog.getByRole('button', {name: '生成预览'}));
  expect(await dialog.findByText('请输入 JSON 对象。没有规则时可填写 {}。')).toBeVisible();
  expect(request.mock.calls.some(([url]) => url === '/api/evaluation/preview')).toBe(false);
  await fireEvent.input(rendererRules, {target: {value: JSON.stringify(saved.renderer.rules)}});
  expect(dialog.getByRole('textbox', {name: '模拟回执前缀'})).toHaveValue('sim_');
  const custom = dialog.getByRole('textbox', {name: '自定义工具（JSON）'});
  await fireEvent.input(custom, {target: {value: 'invalid JSON'}});
  await fireEvent.click(dialog.getByRole('button', {name: '生成预览'}));
  expect(await dialog.findByText('请输入由工具定义组成的 JSON 数组。')).toBeVisible();
  expect(request.mock.calls.some(([url]) => url === '/api/evaluation/preview')).toBe(false);
  const original = request.getMockImplementation()!;
  request.mockImplementation((url, options) => url === '/api/evaluation/preview' ? Promise.resolve(Response.json({
    total: 4, messages: [
      {role: 'assistant', content: '', tool_calls: [{id:'lookup-42', function:{name:'inventory_lookup', arguments:'{}'}}]},
      {role: 'tool', content: 'Available', tool_call_id:'lookup-42'},
      {role: 'user', content: 'Inventory item A'},
    ], tools: saved.tools.definitions,
    targetMessages: [{role: 'assistant', tool_calls: [{function: {name: 'reference_pick', arguments: {item: 'item A'}}}]}],
    expectedValues: ['item A'], source: 'Inventory item A',
  })) : original(url, options));
  await fireEvent.input(custom, {target: {value: JSON.stringify(saved.tools.definitions)}});
  await fireEvent.click(dialog.getByRole('button', {name: '生成预览'}));
  expect(await dialog.findByRole('heading', {name: '发送给模型的消息'})).toBeVisible();
  const preview = request.mock.calls.find(([url]) => url === '/api/evaluation/preview');
  expect(dialog.getByText('inventory_lookup')).toBeVisible();
  expect(dialog.getByText('reference_pick')).toBeVisible();
  expect(dialog.getByRole('region', {name: '参考消息 1 调用 1 的参数'})).toHaveTextContent('item A');
  await fireEvent.click(dialog.getByRole('button', {name: '消息 1 消息原文'}));
  expect(dialog.getByRole('region', {name: '消息 1'})).toHaveTextContent('inventory_lookup');
  expect(dialog.getByRole('region', {name: '消息 1'})).toHaveTextContent('lookup-42');
  expect(dialog.getByRole('region', {name: '消息 2'})).toHaveTextContent('lookup-42');
  expect(payload(preview?.[1]).plan).toEqual({...saved, saveDetails: false});
});

it('omits launch controls before a plan exists and avoids offering the only report twice', async () => {
  const current = report('any-name.gguf');
  const entry = {reportId: current.reportId, name: 'Archived', model: current.model, rows: 1};
  renderEvaluation({assets: [candidate]}, current, {plans: [], reports: [entry]});
  expect(await screen.findByText('还没有保存的方案。')).toBeVisible();
  expect(await screen.findByRole('heading', {name: current.model})).toBeVisible();
  expect(screen.queryByRole('combobox', {name: '查看报告'})).not.toBeInTheDocument();
  expect(screen.queryByRole('combobox', {name: '评测模型'})).not.toBeInTheDocument();
  expect(screen.queryByRole('button', {name: '开始评测'})).not.toBeInTheDocument();
  expect(screen.getByRole('button', {name: '复核第 1 行'})).toBeEnabled();
  expect(screen.getByRole('button', {name: '未通过 0'})).toBeVisible();
  expect(screen.queryByRole('button', {name: /未命中|多余结果|无效结果|重复结果|整行等价命中|未正常结束/})).toBeNull();
});

async function pinAndCompare(other: EvaluationPlan, otherDigest = '3'.repeat(64), basePlan: EvaluationPlan = plan, issue = '') {
  const hit = {...report('fixture').cases[0], expected: 1, calls: 1, hit: 1, passed: false};
  const miss = {...hit, extra: 1, hit: 0, matched: false, automaticPassed: false, passed: true};
  const current = {...report('same.gguf', '6'), judge: 'evaluation-v3', plan: other, cases: [hit, miss, hit], datasetSha256: otherDigest};
  const baseline = {...report('same.gguf', '7'), judge: 'evaluation-v2', plan: basePlan, cases: [miss, hit, miss]};
  const items = [baseline, current].map(r => ({reportId: r.reportId, name: r.plan.name, model: r.model, rows: r.cases.length}));
  const {request} = renderEvaluation({}, baseline, {reports: items});
  const original = request.getMockImplementation()!;
  request.mockImplementation((url, options) => {
    const path = new URL(url, 'http://localhost');
    if (path.pathname !== '/api/selection-report' || path.searchParams.get('report') !== current.reportId) return original(url, options);
    const comparison = path.searchParams.get('baseline') === baseline.reportId ? {baseline: baseline.cases, issue} : undefined;
    return Promise.resolve(Response.json(selectionReportResponse(current, url, comparison)));
  });
  await fireEvent.click(await screen.findByRole('button', {name: '设为基准'}));
  await selectOption('查看报告', /66666666/);
  return request;
}

it('compares effective options only when hidden settings differ', async () => {
  await pinAndCompare({...plan, judge: {...plan.judge, ordered: false, receiptPrefix: 'unused_'}});
  expect(await screen.findByRole('button', {name: '新增匹配 2'})).toBeVisible();
});

it('only compares a Python receipt prefix when tools are active', async () => {
  const original = {...plan, judge: pythonJudge};
  await pinAndCompare({...original, judge: {...pythonJudge, receiptPrefix: 'unused_'}}, undefined, original);
  expect(await screen.findByRole('button', {name: '新增匹配 2'})).toBeVisible();
});

it('keeps receipt differences visible when Python can replay tools', async () => {
  const original = {...plan, judge: pythonJudge, tools: {mode: 'dataset' as const, definitions: []}};
  await pinAndCompare({...original, judge: {...pythonJudge, receiptPrefix: 'changed_'}}, undefined, original, '模拟回执前缀不同，无法对比。');
  expect(await screen.findByText('模拟回执前缀不同，无法对比。')).toBeVisible();
});

it('previews an unnamed draft and preserves unsaved rule edits across judge changes', async () => {
  const {request} = renderEvaluation();
  const create = await screen.findByRole('button', {name: '新建方案'});
  await waitFor(() => expect(create).toBeEnabled());
  await fireEvent.click(create);
  const dialog = within(screen.getByRole('dialog'));
  await fireEvent.click(dialog.getByRole('checkbox', {name: '忽略大小写'}));
  await selectOption('判题方式', 'Python Special Judge');
  const source = 'def judge(case): return False';
  await fireEvent.input(dialog.getByRole('textbox', {name: 'Python 脚本'}), {target: {value: source}});
  await selectOption('判题方式', '文本完全匹配');
  expect(dialog.getByRole('checkbox', {name: '忽略大小写'})).toBeChecked();
  await selectOption('判题方式', 'Python Special Judge');
  expect(dialog.getByRole('textbox', {name: 'Python 脚本'})).toHaveValue(source);
  const original = request.getMockImplementation()!;
  request.mockImplementation((url, options) => url === '/api/evaluation/preview' ? Promise.resolve(Response.json({
    total: 4, targetMessages: [], messages: [], source: 'x', tools: [], expectedValues: ['independent label'],
  })) : original(url, options));
  const preview = dialog.getByRole('button', {name: '生成预览'});
  expect(preview).toBeEnabled();
  await fireEvent.click(preview);
  expect(request.mock.calls.some(([url]) => url === '/api/evaluation/preview')).toBe(true);
  expect(await dialog.findByText('判题标注', {selector: 'summary'})).toBeVisible();
  await fireEvent.click(dialog.getByRole('button', {name: '保存方案'}));
  expect(await dialog.findByText('请输入方案名称。')).toBeVisible();
  expect(request.mock.calls.some(([url]) => url === '/api/evaluation/save')).toBe(false);
});

it('keeps tool replay visible across answer judges and omits irrelevant options', async () => {
  renderEvaluation();
  await fireEvent.click(await screen.findByRole('button', {name: '编辑方案'}));
  const dialog = within(screen.getByRole('dialog'));
  expect(dialog.queryByRole('textbox', {name: '模拟回执前缀'})).toBeNull();
  await selectOption('工具来源', '使用数据集工具');
  const receipt = dialog.getByRole('textbox', {name: '模拟回执前缀'});
  await fireEvent.input(receipt, {target: {value: 'stock_'}});
  await selectOption('判题方式', 'JSON 等值');
  expect(dialog.getByRole('textbox', {name: '模拟回执前缀'})).toHaveValue('stock_');
  expect(dialog.queryByText('忽略首尾空白')).toBeNull();
  expect(dialog.queryByText('接受等价的整行边界')).toBeNull();
  await selectOption('判题方式', '工具调用匹配');
  expect(dialog.getByRole('checkbox', {name: '调用顺序也要一致'})).toBeVisible();
  await selectOption('判题方式', 'Python Special Judge');
  expect(dialog.getByRole('textbox', {name: '模拟回执前缀'})).toHaveValue('stock_');
  expect(dialog.queryByRole('checkbox', {name: '调用顺序也要一致'})).toBeNull();
  expect(dialog.queryByRole('checkbox', {name: '通过时必须正常结束'})).toBeNull();
  expect((dialog.getByRole('textbox', {name: 'Python 脚本'}) as HTMLTextAreaElement).value).toContain('def judge');
});

it.each([false, true])('compares exact Python source after renaming a plan (changed = %s)', async changed => {
  const reference = {...plan, judge: pythonJudge};
  const source = changed ? pythonJudge.source + '\n' : pythonJudge.source;
  await pinAndCompare({...reference, name: 'Renamed comparator', judge: {...pythonJudge, source}}, undefined, reference,
    changed ? '判题规则不同，无法对比。' : '');
  if (changed) {
    expect(await screen.findByText('判题规则不同，无法对比。')).toBeVisible();
  } else {
    expect(await screen.findByRole('button', {name: '新增匹配 2'})).toBeVisible();
  }
});

it('imports UTF-8 Python and reruns an unchanged model response after a direct script edit', async () => {
  const {request} = renderEvaluation();
  const original = request.getMockImplementation()!;
  const rejected = pythonJudge.source.replace('Result.pass_()', 'Result.fail("拒绝试判")');
  const trial = JSON.stringify([{message: {role: 'assistant', content: 'answer', tool_calls: []}, finish_reason: 'length'}]);
  request.mockImplementation((url, options) => {
    if (url !== '/api/evaluation/preview') return original(url, options);
    const {plan: submitted} = payload(options);
    const matched = submitted.judge.source === pythonJudge.source;
    return Promise.resolve(Response.json({
      total: 4, messages: [], tools: [], expectedValues: ['answer'], source: 'example', targetMessages: [],
      trial: {matched, automaticPassed: matched, compared: matched, unmet: [], expected: 1, expectedKeys: ['answer'], hit: Number(matched),
        calls: [], ...(matched ? {items: [{value: 'answer', outcome: 'hit', error: null, targetIndex: 0}]} : {reason: '拒绝试判'})},
    }));
  });

  await fireEvent.click(await screen.findByRole('button', {name: '编辑方案'}));
  await selectOption('判题方式', 'Python Special Judge');
  const editor = screen.getByRole('dialog');
  const dialog = within(editor);
  const fill = (name: string, value: string) => fireEvent.input(dialog.getByRole('textbox', {name}), {target: {value}});
  const run = () => fireEvent.click(dialog.getByRole('button', {name: '试判样本'}));
  const pickFile = async (name: string, bytes: Uint8Array) => {
    const file = new File([Uint8Array.from(bytes)], name);
    Object.defineProperty(file, 'arrayBuffer', {value: async () => bytes.buffer});
    await fireEvent.change(editor.querySelector('input[type="file"]')!, {target: {files: [file]}});
  };
  const sourceEditor = dialog.getByRole('textbox', {name: 'Python 脚本'});
  await pickFile('different-name.py', new TextEncoder().encode(rejected));
  await waitFor(() => expect(sourceEditor).toHaveValue(rejected));
  await pickFile('broken.py', new Uint8Array([255]));
  expect(await dialog.findByText('无法读取脚本，请选择 UTF-8 编码的 .py 文件。')).toBeVisible();
  expect(sourceEditor).toHaveValue(rejected);

  await fill('样本序号', '2');
  await fill('试判响应（JSON）', '[{"message":{"role":"assistant"}}]');
  await run();
  expect(dialog.getByText('请填写最多 6 轮的 JSON 数组，每轮须包含 assistant 消息与 finish_reason。')).toBeVisible();
  expect(request.mock.calls.some(([url]) => url === '/api/evaluation/preview')).toBe(false);
  await fill('试判响应（JSON）', trial);
  await run();
  let result = within(await dialog.findByRole('region', {name: '试判结果'}));
  expect(result.getByRole('status')).toHaveTextContent('未通过');
  expect(result.getByRole('region', {name: '判题说明'})).toHaveTextContent('拒绝试判');
  expect(result.queryByText(/未命中|命中 0/)).toBeNull();

  await fill('Python 脚本', pythonJudge.source);
  expect(dialog.queryByRole('region', {name: '试判结果'})).toBeNull();
  await run();
  result = within(await dialog.findByRole('region', {name: '试判结果'}));
  expect(result.getByRole('status')).toHaveTextContent('通过 命中 1 / 1');
  expect(result.getByRole('region', {name: '比较项 1 的比较值'})).toHaveTextContent('answer');
  expect(result.getByText('对应标注 1')).toBeVisible();
  const submissions = request.mock.calls.filter(([url]) => url === '/api/evaluation/preview').map(([, options]) => payload(options));
  expect(submissions).toHaveLength(2);
  for (const [index, source] of [rejected, pythonJudge.source].entries()) {
    expect(submissions[index]).toMatchObject({row: 2, trial});
    expect(submissions[index].plan.judge).toEqual({...pythonJudge, source});
  }
});

it('shows the exact saved Python script and no comparison metrics for a verdict-only report', async () => {
  const saved = report('inventory.gguf');
  const active = {...plan, tools: {mode: 'dataset', definitions: []},
    judge: {...pythonJudge, receiptPrefix: 'stock_'}};
  const {request} = renderEvaluation({}, {...saved, plan: active, cases: [{...saved.cases[0], compared: false, expected: 1,
    completed: false, matched: false, automaticPassed: false}]});
  const original = request.getMockImplementation()!;
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: saved.reportId, row: 1, retention: 'saved', messages: [], tools: [], source: 'inventory', expectedValues: ['label'],
    actual: {status: 'recorded', reason: '库存记录需要复核', turns: [{finishReason: 'length', content: '', calls: []}]},
    review: {revision: 0, disposition: 'pass', note: '', passed: true, automaticPassed: false},
  })) : original(url, options));
  expect((await screen.findByText(/按规则通过 0 \/ 1/)).closest('[role=status]')).toHaveTextContent('人工改判 1 条，最终通过 1 / 1');
  expect(screen.queryByText('召回率')).toBeNull();
  expect(screen.queryByText(/未命中/)).toBeNull();
  await fireEvent.click(screen.getByText('Text comparison', {selector: 'summary span'}));
  expect(screen.getByText('stock_')).toBeVisible();
  await fireEvent.click(screen.getByText('Python 判题脚本', {selector: 'summary'}));
  expect(screen.getByRole('region', {name: 'Python 判题脚本'}).textContent).toBe(pythonJudge.source);
  await fireEvent.click(screen.getByRole('button', {name: '复核第 1 行'}));
  const dialog = within(await screen.findByRole('dialog'));
  expect(await dialog.findByRole('region', {name: '判题说明'})).toHaveTextContent('库存记录需要复核');
  await fireEvent.click(dialog.getByText('判题详情', {selector: 'summary'}));
  expect(dialog.getByText('label')).toBeVisible();
  expect(dialog.queryByText('未命中')).toBeNull();
});

it.each([
  ['exact', {requireCompletion: false, trim: true, ignoreCase: false}],
  ['json', {requireCompletion: false}],
  ['calls', {requireCompletion: false, ordered: true}],
] as const)('shows the saved %s parameters without inferring intent from zero labels', async (kind, parameters) => {
  const current = report('same.gguf');
  const judge = {...plan.judge, kind};
  renderEvaluation({}, {...current, plan: {...plan, judge}});
  await fireEvent.click(await screen.findByText('Text comparison', {selector: 'summary span'}));
  await fireEvent.click(screen.getByText('判题参数', {selector: 'summary'}));
  const saved = screen.getByRole('region', {name: '判题参数'});
  expect(JSON.parse(saved.textContent!)).toEqual(parameters);
  expect(screen.queryByText(/无需调用工具的|仅用于统计|结束状态不影响|准确率按整条|接受等价的整行边界|最后一轮须/)).toBeNull();
  expect(screen.queryByText('报告详情与计分说明')).toBeNull();
});

it('keeps an archive limited to its recorded policy and identifiers', async () => {
  const archived = report('archive.gguf');
  renderEvaluation({}, archived);
  await fireEvent.click(await screen.findByText('本次评测设置'));
  await fireEvent.click(screen.getByText('判题参数', {selector: 'summary'}));
  expect(JSON.parse(screen.getByRole('region', {name: '判题参数'}).textContent!))
    .toEqual({requireCompletion: false});
  expect(screen.queryByText('模拟回执前缀')).toBeNull();
});

it('compares renamed plans by raw scores, keeps row numbers and clears the change filter on unpin', async () => {
  const request = await pinAndCompare({...plan, id: 'other', name: 'Other display name', saveDetails: !plan.saveDetails});
  expect(await screen.findByText('基准 33.33%（1 / 3）')).toBeVisible();
  expect(screen.getByText('66.67%')).toBeVisible();
  await fireEvent.click(screen.getByRole('button', {name: '新增匹配 2'}));
  await waitFor(() => expect(screen.queryByRole('button', {name: '复核第 2 行'})).toBeNull());
  expect(screen.getByRole('button', {name: '复核第 3 行'})).toBeVisible();
  await fireEvent.click(screen.getByRole('button', {name: '不再匹配 1'}));
  expect(await screen.findByRole('button', {name: '复核第 2 行'})).toBeVisible();
  expect(screen.queryByRole('button', {name: '复核第 1 行'})).toBeNull();
  await fireEvent.click(screen.getByRole('button', {name: '取消对比'}));
  expect(await screen.findByRole('button', {name: '复核第 1 行'})).toBeVisible();
  expect(screen.queryByRole('button', {name: /新增匹配/})).toBeNull();
  expect(request.mock.calls.some(([url]) => url.includes('selection-case'))).toBe(false);
});

it.each([
  ['输入格式不同', {...plan, renderer: {...plan.renderer, numberLines: !plan.renderer.numberLines}}, undefined],
  ['工具定义不同', {...plan, tools: {...plan.tools, mode: 'dataset' as const}}, undefined],
  ['判题规则不同', {...plan, judge: {...plan.judge, trim: !plan.judge.trim}}, undefined],
  ['测试数据或标注不同', plan, 'a'.repeat(64)],
] as const)('refuses a comparison under the same name when %s', async (reason, other, digest) => {
  await pinAndCompare(other, digest, plan, `${reason}，无法对比。`);
  expect(await screen.findByText(new RegExp(reason))).toBeVisible();
  expect(screen.queryByRole('button', {name: /新增匹配/})).toBeNull();
});

it('identifies distinct reports even if their names match and preserves the selected report on refresh', async () => {
  const recent = report('same.gguf', '5');
  const prior = report('same.gguf', '2');
  const items = [prior, recent].map(item => ({reportId: item.reportId, name: 'A', model: item.model, rows: 1}));
  const {request, latestReport, snapshot} = renderEvaluation({}, recent, {reports: items});
  const original = request.getMockImplementation()!;
  request.mockImplementation((url, options) => url === `/api/selection-report?report=${prior.reportId}`
    ? Promise.resolve(Response.json(selectionReportResponse(prior, url))) : original(url, options));
  const select = await screen.findByRole('combobox', {name: '查看报告'});
  await waitFor(() => expect(select).toHaveTextContent('A 最新'));
  expect(select).not.toHaveTextContent('same.gguf');
  expect(screen.getByRole('heading', {name: 'same.gguf'})).toBeVisible();
  await fireEvent.keyDown(select, {key: 'ArrowDown'});
  await screen.findByRole('listbox');
  expect(screen.getAllByRole('option')).toHaveLength(2);
  expect(screen.getAllByRole('option', {name: /same\.gguf/})).toHaveLength(2);
  await fireEvent.click(screen.getByRole('option', {name: /22222222/}));
  await waitFor(() => expect(select).toHaveTextContent('22222222'));
  await fireEvent.click(screen.getByRole('button', {name: '刷新报告'}));
  await waitFor(() => expect(request.mock.calls.filter(([url]) => url.endsWith(prior.reportId))).toHaveLength(2));
  await waitFor(() => expect(screen.getByRole('button', {name: '刷新报告'})).toBeEnabled());
  expect(select).toHaveTextContent('22222222');
  await selectOption('查看报告', /A 最新/);
  await waitFor(() => expect(select).toHaveTextContent('55555555'));
  latestReport.value = report('replacement.gguf', '7');
  snapshot.value = {...snapshot.value, evaluation: {status:'completed', revision: 9}};
  expect(await screen.findByRole('heading', {name: 'replacement.gguf'})).toBeVisible();
});

it('opens a historical generic report after its temporary details expired', async () => {
  const history = {...report('archived-demo.gguf', '8'), judge: 'evaluation-v1', plan, evidence: false,
    cases: [{...report('unused').cases[0], hit: 1, expected: 1, calls: 1}]};
  const {request} = renderEvaluation({}, report('latest.gguf'), {reports: [
    {reportId: history.reportId, name: plan.name, model: history.model, rows: 1},
  ]});
  const original = request.getMockImplementation()!;
  request.mockImplementation((url, options) => {
    if (url === `/api/selection-report?report=${history.reportId}`) return Promise.resolve(Response.json(selectionReportResponse(history, url)));
    if (url === `/api/selection-case?report=${history.reportId}&row=1`) return Promise.resolve(Response.json({
      reportId: history.reportId, row: 1, source: null, expectedValues: null, messages: null, tools: null,
      retention: 'expired', actual: {status: 'expired', turns: [], truncated: false},
      review: {revision: 0, disposition: 'auto', note: '', passed: true, automaticPassed: true},
    }));
    return original(url, options);
  });
  await screen.findByRole('combobox', {name: '查看报告'});
  await selectOption('查看报告', /Text comparison archived-demo/);
  expect(await screen.findByRole('heading', {name: history.model})).toBeVisible();
  expect(screen.getByText('100.00%')).toBeVisible();
  expect(screen.queryByRole('button', {name: '编辑历史判题规则'})).not.toBeInTheDocument();
  await fireEvent.click(screen.getByRole('button', {name: '复核第 1 行'}));
  const dialog = within(screen.getByRole('dialog', {name: '复核第 1 行'}));
  expect(await dialog.findByText(/逐条详情已过期/)).toBeVisible();
  expect(dialog.getByText(/匹配 1 \/ 1/)).toBeVisible();
  expect(dialog.queryByRole('heading', {name: '模型输出'})).not.toBeInTheDocument();
  expect(dialog.getByRole('combobox', {name: '判定方式'})).toBeVisible();
});

it.each(['saved', 'temporary'] as const)('shows identical complete request/response detail for a %s generic report', async retention => {
  const tool = {type: 'function', function: {name: 'inventory_lookup', description: '', parameters: {type: 'object'}}};
  const reportPlan = {...plan, saveDetails: retention === 'saved', tools: {mode: 'custom', definitions: [tool]},
    judge: {...plan.judge, kind: 'calls' as const}};
  const saved = {...report('inventory.gguf', '7'), judge: 'evaluation-v1', plan: reportPlan,
    cases: [{...report('unused').cases[0], hit: 1, expected: 1, calls: 1}]};
  const {request, snapshot} = renderEvaluation({}, saved);
  const original = request.getMockImplementation()!;
  const messages = [{role: 'system', content: 'Check availability.'}, {role: 'user', content: 'Look up the current count.'}];
  const assistant = {role: 'assistant', content: null, tool_calls: [{type: 'function', id: 'call-9', function: {name: 'inventory_lookup', arguments: '{}'}}]};
  const addition = {role: 'tool', content: '{"count":7}', tool_call_id: 'call-9'};
  const response = {role: 'assistant', content: '', reasoning_content: null};
  const requestOptions = {model: 'inventory.gguf', temperature: 0, max_completion_tokens: 128, chat_template_kwargs: {enable_thinking: false}, tool_choice: 'auto'};
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: saved.reportId, row: 1, retention, messages, tools: [tool], requestOptions,
    targetMessages: [assistant, addition, response], source: 'Original sample', expectedValues: ['{"name": "inventory_lookup", "arguments": {}}'],
    actual: {status: 'recorded', turns: [
      {finishReason: 'tool_calls', content: null, additions: [], response: assistant,
        calls: [{name: 'inventory_lookup', arguments: '{}', value: null, outcome: 'hit', error: null}]},
      {finishReason: 'stop', content: '', calls: [], additions: [assistant, addition], response},
    ]},
    review: {revision: 0, disposition: 'auto', note: '', passed: true, automaticPassed: true},
  })) : original(url, options));

  expect(await screen.findByText(retention === 'saved' ? '逐条详情以明文保存在本机。' : '逐条详情仅在内存中暂存。')).toBeVisible();
  await fireEvent.click(screen.getByRole('button', {name: '复核第 1 行'}));
  const dialog = within(screen.getByRole('dialog', {name: '复核第 1 行'}));
  expect(await dialog.findByRole('radio', {name: '请求消息'})).toBeVisible();
  expect(dialog.getByRole('region', {name: '请求消息 1'}).textContent).toBe(messages[0].content);
  expect(dialog.getByRole('region', {name: '请求消息 2'}).textContent).toBe(messages[1].content);
  const outputs = within(dialog.getByRole('region', {name: '输出对比'}));
  const json = (name: string) => JSON.parse(dialog.getByRole('region', {name}).textContent ?? '');
  expect(json('参考消息 1 调用 1 的参数')).toEqual({});
  await fireEvent.click(outputs.getByRole('button', {name: '参考消息 1 消息原文'}));
  await fireEvent.click(outputs.getByRole('button', {name: '模型消息 1 消息原文'}));
  expect(json('参考消息 1')).toEqual(assistant);
  expect(json('模型消息 1')).toEqual(assistant);
  expect(json('模型消息 2')).toEqual(response);
  expect(outputs.queryByText('完整请求')).toBeNull();
  await fireEvent.click(outputs.getByText('参考对话中的工具回执'));
  expect(json('参考消息 2')).toEqual(addition);
  expect(await expandJson(dialog, '工具定义')).toEqual([tool]);
  await fireEvent.click(dialog.getByRole('radio', {name: '完整请求'}));
  expect(json('第 1 轮请求原文')).toEqual({...requestOptions, messages, tools: [tool]});
  await fireEvent.click(dialog.getByRole('button', {name: '下一轮'}));
  expect(json('第 2 轮请求原文')).toEqual({...requestOptions, messages: [...messages, assistant, addition], tools: [tool]});
  await fireEvent.click(dialog.getByRole('radio', {name: '请求消息'}));
  expect(json('请求消息 4')).toEqual(addition);

  snapshot.value = {...snapshot.value, evaluation: {status: 'failed', revision: 8}};
  await nextTick();
  expect(dialog.getByRole('heading', {name: '数据集参考输出'})).toBeVisible();
  snapshot.value = {...snapshot.value, evaluation: {status: 'completed', revision: 9}};
  if (retention === 'temporary') {
    expect(await dialog.findByText(/逐条详情已过期/)).toBeVisible();
    expect(dialog.queryByRole('heading', {name: '数据集参考输出'})).not.toBeInTheDocument();
    expect(dialog.getByRole('combobox', {name: '判定方式'})).toBeVisible();
  } else {
    await nextTick();
    expect(dialog.getByRole('heading', {name: '数据集参考输出'})).toBeVisible();
  }
});

it.each([false, true])('pairs reversed selections without crediting invalid or missing calls (truncated = %s)', async truncated => {
  const saved = {...report('inventory.gguf'), judge: 'evaluation-v1', plan: {...plan, judge: pythonJudge},
    cases: [{...report('unused').cases[0], expected: 3, calls: 4, hit: 2, duplicate: 1, invalid: 1, matched: false, automaticPassed: false, passed: false}]};
  const {request} = renderEvaluation({}, saved);
  const original = request.getMockImplementation()!;
  const call = {name: 'lookup', arguments: '{}', error: null};
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: saved.reportId, row: 1, retention: 'saved', messages: [], tools: [], source: 'a b c', expectedValues: ['a','b','c'],
    actual: {status: 'recorded', truncated, turns: [
      {finishReason: 'tool_calls', content: null, calls: [
        {...call, value: 'B', outcome: 'hit', targetIndex: 1}, {...call, value: 'a', outcome: 'hit', targetIndex: 0},
        {...call, value: 'a', outcome: 'duplicate'}, {...call, value: 'c', outcome: 'invalid', error: 'schema'},
      ]},
    ]}, review: {revision: 0, disposition: 'auto', note: '', passed: false, automaticPassed: false},
  })) : original(url, options));

  await fireEvent.click(await screen.findByRole('button', {name: '复核第 1 行'}));
  const output = await screen.findByRole('region', {name: '输出对比'});
  expect(output).toHaveTextContent('没有可核验的参考消息。');
  expect(output).not.toHaveTextContent('未命中');
  const judge = screen.getByText('判题详情');
  await fireEvent.click(judge);
  const results = judge.closest('details')!.querySelectorAll('.evaluation-result');
  expect(results).toHaveLength(5);
  expect(Array.from(results, row => row.querySelector('pre')?.textContent)).toEqual(['a', 'b', 'c', 'a', 'c']);
  expect(results[1]).toHaveTextContent('已命中');
  expect(results[1]).toHaveTextContent('比较值B');
  expect(Boolean(within(judge.closest('details')!).queryByText('未命中'))).toBe(!truncated);
  expect(Boolean(within(output).queryByText('输出记录不完整。'))).toBe(truncated);
  expect(results[3]).toHaveTextContent('重复结果');
  expect(results[4]).toHaveTextContent('无效结果');
  expect(output.querySelector('details')).toBeNull();
});

it.each([
  ['match', 'Blue', 'Blue', true],
  ['renamed', 'Other', 'Other', true],
  ['match', 'Blue', 'Blue ', false],
  ['match', 'Blue', 'blue', false],
])('combines only verbatim answers for %s (%s vs %s)', async (name, expected, answer, same) => {
  const saved = {...report(name), judge: 'evaluation-v1', plan};
  const {request} = renderEvaluation({}, saved);
  const original = request.getMockImplementation()!;
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: saved.reportId, row: 1, retention: 'saved', messages: [], tools: [], source: 'color', expectedValues: [expected],
    targetMessages: [{role: 'assistant', content: expected}],
    actual: {status: 'recorded', turns: [{finishReason: 'stop', content: answer, calls: [], response: {role: 'assistant', content: answer}}]},
    review: {revision: 0, disposition: 'auto', note: '', passed: true, automaticPassed: true},
  })) : original(url, options));
  await fireEvent.click(await screen.findByRole('button', {name: '复核第 1 行'}));
  const output = await screen.findByRole('region', {name: '输出对比'});
  expect(Array.from(output.querySelectorAll('pre'), el => el.textContent)).toEqual(same ? [expected] : [expected, answer]);
});

it('compares the rendered reference and keeps original calls outside the comparison', async () => {
  const item = {...report('sample.gguf'), plan: {...plan, judge: pythonJudge}};
  const {request} = renderEvaluation({}, item);
  const original = request.getMockImplementation()!;
  const args = {startLine: 2, endLine: 2};
  const batch = (name: string, params: unknown) => ({
    role: 'assistant', content: '', tool_calls: [{type: 'function', function: {name, arguments: params}}],
  });
  const reply = batch('select_line', JSON.stringify(args));
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: item.reportId, row: 1, retention: 'saved', source: 'red\\nblue', expectedValues: ['blue'], tools: [],
    messages: [{role: 'user', content: 'red\\nblue'}],
    targetMessages: [batch('gold_label', {word: 'blue'}), {role: 'assistant', content: 'ack'}],
    referenceCalls: batch('select_line', args).tool_calls,
    actual: {status: 'recorded', turns: [{finishReason: 'tool_calls', response: reply,
      calls: [{name: 'select_line', arguments: JSON.stringify(args), value: 'blue', outcome: 'hit'}]}]},
    review: {revision: 0, disposition: 'auto', note: '', passed: true, automaticPassed: true},
  })) : original(url, options));
  await fireEvent.click(await screen.findByRole('button', {name: '复核第 1 行'}));
  const dialog = within(screen.getByRole('dialog'));
  const output = within(await dialog.findByRole('region', {name: '输出对比'}));
  expect(output.getByText('方案参考输出')).toBeVisible();
  expect(output.getAllByText('select_line')).toHaveLength(2);
  for (const heading of ['方案参考输出', '模型输出']) {
    const column = within(output.getByRole('heading', {name: heading}).parentElement!);
    expect(column.getByText('1 次调用')).toBeVisible();
    expect(!!column.queryByText('第 1 轮')).toBe(heading === '模型输出');
  }
  expect(output.queryByText('第 2 轮')).toBeNull();
  expect(output.queryByText('空回复，无工具调用。')).toBeNull();
  expect(output.queryByText('gold_label')).toBeNull();
  for (const label of ['参考调用', '模型消息 1']) {
    expect(output.getByRole('region', {name: label + ' 调用 1 的参数'}).textContent).toBe(JSON.stringify(args, null, 2));
  }
  await fireEvent.click(output.getByRole('button', {name: '参考调用 调用原文'}));
  expect(JSON.parse(output.getByRole('region', {name: '参考调用'}).textContent!)).toEqual(batch('select_line', args).tool_calls);
  await fireEvent.click(output.getByRole('button', {name: '模型消息 1 消息原文'}));
  expect(JSON.parse(output.getByRole('region', {name: '模型消息 1'}).textContent!)).toEqual(reply);
  await fireEvent.click(dialog.getByText('数据集原始标注'));
  expect(dialog.getByText('gold_label')).toBeVisible();
  expect(dialog.getByText(/原标注与方案参考输出的工具名不同/)).toHaveTextContent('select_line');
  expect(dialog.getByText('ack')).toBeVisible();
});

it.each([false, true])('numbers only recorded replies when a follow-up exists (%s)', async followUp => {
  const item = {...report('example.gguf'), plan: {...plan, judge: pythonJudge}};
  const {request} = renderEvaluation({}, item);
  const original = request.getMockImplementation()!;
  const call = {type: 'function', function: {name: 'extract', arguments: {startLine: 1, endLine: 1}}};
  const stop = {role: 'assistant', content: ''};
  const turns = [{finishReason: 'stop', response: stop, calls: []}];
  const first = {finishReason: 'tool_calls', response: {...stop, tool_calls: [call]},
    calls: [{name: 'extract', arguments: '{}', value: 'word', outcome: 'hit'}]};
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: item.reportId, row: 1, retention: 'saved', source: 'word', expectedValues: followUp ? ['word'] : [],
    messages: [{role: 'user', content: 'word'}], tools: [], targetMessages: [stop], referenceCalls: followUp ? [call] : [],
    actual: {status: 'recorded', turns: followUp ? [first, ...turns] : turns},
    review: {revision: 0, disposition: 'auto', note: '', passed: true, automaticPassed: true},
  })) : original(url, options));
  await fireEvent.click(await screen.findByRole('button', {name: '复核第 1 行'}));
  const output = within(await screen.findByRole('region', {name: '输出对比'}));
  expect(output.getByText('方案参考输出')).toBeVisible();
  expect(output.getAllByText('空回复，无工具调用。')).toHaveLength(1);
  expect(output.queryAllByText('第 2 轮')).toHaveLength(followUp ? 1 : 0);
  expect(output.queryAllByText('无需调用工具。')).toHaveLength(followUp ? 0 : 1);
});

it.each([['reference', 'locate', 'A'], ['locate', 'locate', 'B']])(
  'keeps native calls apart when the judge matched the same value (%s, %s, %s)', async (name, actualName, label) => {
    const item = {...report('report.gguf'), plan: {...plan, judge: pythonJudge}};
    const {request} = renderEvaluation({}, item);
    const original = request.getMockImplementation()!;
    const message = (tool: string, tag: string) => ({
      role: 'assistant', tool_calls: [{function: {name: tool, arguments: {text: 'blue', tag}}}],
    });
    const reference = message(name, label);
    const response = message(actualName, 'A');
    request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
      reportId: item.reportId, row: 1, retention: 'saved', source: 'blue', expectedValues: ['blue'], tools: [],
      messages: [{role: 'user', content: 'Find'}, {role: 'tool', content: 'blue', tool_call_id: 'prior'}],
      targetMessages: [reference], actual: {status: 'recorded', turns: [{finishReason: 'tool_calls', response,
        calls: [{name: actualName, arguments: '{}', value: 'blue', outcome: 'hit'}]}]},
      review: {revision: 0, disposition: 'auto', note: '', passed: true, automaticPassed: true},
    })) : original(url, options));
    await fireEvent.click(await screen.findByRole('button', {name: '复核第 1 行'}));
    const dialog = within(screen.getByRole('dialog'));
    expect(JSON.parse((await dialog.findByRole('region', {name: '参考消息 1 调用 1 的参数'})).textContent!)).toEqual({text: 'blue', tag: label});
    expect(JSON.parse(dialog.getByRole('region', {name: '模型消息 1 调用 1 的参数'}).textContent!)).toEqual({text: 'blue', tag: 'A'});
    await fireEvent.click(dialog.getByRole('button', {name: '参考消息 1 消息原文'}));
    await fireEvent.click(dialog.getByRole('button', {name: '模型消息 1 消息原文'}));
    expect(JSON.parse(dialog.getByRole('region', {name: '参考消息 1'}).textContent!)).toEqual(reference);
    expect(JSON.parse(dialog.getByRole('region', {name: '模型消息 1'}).textContent!)).toEqual(response);
    expect(JSON.parse(dialog.getByRole('region', {name: '请求消息 2'}).textContent!)).toMatchObject({tool_call_id: 'prior'});
  },
);

it.each([
  {extra: {tool_calls: []}, plain: true},
  {extra: {tool_calls: [], name: 'participant'}, plain: false},
  {extra: {tool_calls: 'invalid'}, plain: false},
])('compares plain replies without hiding other message fields ($extra)', async ({extra, plain}) => {
  const item = {...report('text.gguf'), plan: {...plan, saveDetails: true}};
  const {request} = renderEvaluation({}, item);
  const original = request.getMockImplementation()!;
  const response = {role: 'assistant', content: 'different', ...extra};
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: item.reportId, row: 1, retention: 'saved', messages: [], tools: [], source: '', expectedValues: ['answer'],
    targetMessages: [{role: 'assistant', content: 'answer', tool_calls: []}],
    actual: {status: 'recorded', turns: [{finishReason: 'stop', calls: [], response}]},
    review: {revision: 0, disposition: 'auto', note: '', passed: false, automaticPassed: false},
  })) : original(url, options));
  await fireEvent.click(await screen.findByRole('button', {name: '复核第 1 行'}));
  const comparison = within(await screen.findByRole('region', {name: '输出对比'}));
  expect(comparison.getByRole('region', {name: '参考消息 1'}).textContent).toBe('answer');
  const body = comparison.getByRole('region', {name: '模型消息 1'}).textContent!;
  if (plain) expect(body).toBe('different');
  else expect(JSON.parse(body)).toEqual(response);
});

it('represents an empty text answer and omits the tools field from a text-only request', async () => {
  const saved = {...report('text-only.gguf'), judge: 'evaluation-v1', plan: {...plan, saveDetails: true}};
  const {request} = renderEvaluation({}, saved);
  const original = request.getMockImplementation()!;
  const messages = [{role: 'user', content: ''}];
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: saved.reportId, row: 1, retention: 'saved', messages, tools: [], source: '', expectedValues: [''],
    targetMessages: [{role: 'assistant', content: ''}], requestOptions: {model: 'text-only.gguf'}, actual: {status: 'recorded', turns: [
      {finishReason: 'stop', content: '', calls: [], additions: [], response: {role: 'assistant', content: '', tool_calls: []}},
    ]}, review: {revision: 0, disposition: 'auto', note: '', passed: true, automaticPassed: true},
  })) : original(url, options));
  await fireEvent.click(await screen.findByRole('button', {name: '复核第 1 行'}));
  const dialog = within(screen.getByRole('dialog', {name: '复核第 1 行'}));
  expect(await within(await dialog.findByRole('region', {name: '输出对比'})).findByText('空回复，无工具调用。')).toBeVisible();
  expect(dialog.getByRole('heading', {name: '参考输出与模型输出一致'})).toBeVisible();
  await fireEvent.click(dialog.getByRole('radio', {name: '完整请求'}));
  const requestBody = dialog.getByRole('region', {name: '第 1 轮请求原文'});
  expect(JSON.parse(requestBody.textContent!)).toEqual({model: 'text-only.gguf', messages});
});

it.each([
  ['plain', 'sample code', 'sample code'],
  ['renamed', 'renamed code', 'renamed code'],
  ['numbered', 'sample code', '1 | sample code'],
  ['spaces', 'sample code', 'sample code '],
])('shows one primary input while retaining distinct raw evidence (%s)', async (_, source, content) => {
  const item = {...report('same.gguf'), plan: {...plan, judge: pythonJudge}};
  const {request} = renderEvaluation({}, item);
  const original = request.getMockImplementation()!;
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: item.reportId, row: 1, retention: 'saved', source, expectedValues: ['code'], tools: [],
    messages: [{role: 'system', content: source}, {role: 'user', content}],
    actual: {status: 'recorded', turns: [{finishReason: 'stop', content: '', calls: []}]},
    review: {revision: 0, disposition: 'auto', note: '', passed: false, automaticPassed: false},
  })) : original(url, options));
  await fireEvent.click(await screen.findByRole('button', {name: '复核第 1 行'}));
  const dialog = within(screen.getByRole('dialog'));
  await dialog.findByRole('region', {name: '输出对比'});
  expect(dialog.getByRole('region', {name: '请求消息 1'}).textContent).toBe(source);
  expect(dialog.getByRole('region', {name: '请求消息 2'}).textContent).toBe(content);
  expect(dialog.queryByRole('region', {name: '测试输入原文'})).toBeNull();
  await fireEvent.click(dialog.getByRole('radio', {name: '样本原文'}));
  expect(dialog.queryByRole('region', {name: '请求消息 2'})).toBeNull();
  const displayed = dialog.getByRole('region', {name: '测试输入原文'});
  expect(displayed.textContent).toBe(source);
  expect(displayed.querySelector('mark')).toBeNull();
});

it.each([false, true])('confirms the selected revision and detail retention (%s) before starting', async saveDetails => {
  const {snapshot, onRefresh, request} = renderEvaluation({assets: [candidate]}, {status: 'missing'}, {plans: [{...plan, saveDetails}]});
  await selectModel(candidate.name);
  await fireEvent.click(screen.getByRole('button', {name: '开始评测'}));
  const dialog = screen.getByRole('dialog', {name: '开始评测？'});
  expect(within(dialog).getByText(candidate.path)).toBeVisible();
  expect(within(dialog).getByText('Text comparison')).toBeVisible();
  expect(within(dialog).getByText('第 3 版')).toBeVisible();
  expect(within(dialog).getByText('Text fixtures')).toBeVisible();
  expect(within(dialog).getByText('第 5 版')).toBeVisible();
  expect(within(dialog).getByText('测试集')).toBeVisible();
  expect(within(dialog).getByText(saveDetails ? /以明文保存在本机/ : /逐条详情只保留在内存中/)).toBeVisible();
  expect(request.mock.calls.every(([, options]) => options?.method !== 'POST')).toBe(true);

  snapshot.value = {...snapshot.value, revision: 8};
  await fireEvent.click(within(dialog).getByRole('button', {name: '确认开始评测'}));
  await waitFor(() => expect(dialog).not.toBeInTheDocument());
  const posts = request.mock.calls.filter(([, options]) => options?.method === 'POST');
  expect(posts).toHaveLength(1);
  expect(posts[0][0]).toBe('/api/evaluation/start');
  expect(posts[0][1]?.headers).toEqual(expect.objectContaining({'X-Veto-CSRF': initialSnapshot.csrf}));
  expect(JSON.parse(String(posts[0][1]?.body))).toEqual({asset: candidate.id, confirmed: true, revision: 7,
    planId: plan.id, planRevision: plan.revision});
  expect(onRefresh).toHaveBeenCalledTimes(1);
});

it('keeps the model selection and prior report after an admission error', async () => {
  const {disabled, request, snapshot} = renderEvaluation({assets: [candidate]}, report('previous.gguf'));
  const fetchReport = request.getMockImplementation()!;
  request.mockImplementation((url, options) => options?.method === 'POST'
    ? Promise.resolve(Response.json({error: '评测输出目录空间不足'}, {status: 409})) : fetchReport(url, options));
  expect(await screen.findByRole('heading', {name: 'previous.gguf'})).toBeVisible();
  await selectModel(candidate.name);
  disabled.value = true;
  await nextTick();
  expect(screen.getByRole('button', {name: '开始评测'})).toBeDisabled();
  disabled.value = false;
  snapshot.value = {...snapshot.value, busy: true};
  await nextTick();
  expect(screen.getByRole('button', {name: '开始评测'})).toBeDisabled();

  snapshot.value = {...snapshot.value, busy: false};
  await nextTick();
  await fireEvent.click(screen.getByRole('button', {name: '开始评测'}));
  const dialog = screen.getByRole('dialog', {name: '开始评测？'});
  await fireEvent.click(within(dialog).getByRole('button', {name: '确认开始评测'}));
  expect(await within(dialog).findByText('评测输出目录空间不足')).toBeVisible();
  await fireEvent.click(within(dialog).getByRole('button', {name: '返回'}));
  await waitFor(() => expect(dialog).not.toBeInTheDocument());
  expect(screen.getByRole('combobox', {name: '评测模型'})).toHaveTextContent(candidate.name);
  expect(screen.getByRole('heading', {name: 'previous.gguf'})).toBeVisible();
});

it('shows live counts and can cancel while the evaluator owns the busy state', async () => {
  const {snapshot, onRefresh, request} = renderEvaluation({busy: true, assets: [candidate],
    evaluation: {status: 'running', model: 'active.gguf', processed: 4, total: 27}}, report('previous.gguf'));
  expect(await screen.findByText('已处理 4 / 27 条输入')).toBeVisible();
  expect(screen.getByRole('progressbar', {name: '评测进度'})).toBeVisible();
  expect(screen.queryByRole('button', {name: '开始评测'})).not.toBeInTheDocument();
  const cancel = screen.getByRole('button', {name: '取消评测'});
  await fireEvent.click(cancel);
  const dialog = screen.getByRole('dialog', {name: '取消当前评测？'});
  await fireEvent.click(within(dialog).getByRole('button', {name: '继续评测'}));
  expect(request.mock.calls.every(([, options]) => options?.method !== 'POST')).toBe(true);
  await fireEvent.click(cancel);
  onRefresh.mockImplementation(async () => {
    snapshot.value = {...snapshot.value, busy: false, revision: 8, evaluation: {status: 'cancelled', model: 'active.gguf', message: '评测已取消。'}};
  });
  await fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: '确认取消评测'}));

  expect(await screen.findByText('评测已取消')).toBeVisible();
  expect(screen.queryByText('评测已取消。')).toBeNull();
  expect(screen.getByText('下方是上次完成的评测报告。')).toBeVisible();
  expect(screen.getByRole('heading', {name: 'previous.gguf'})).toBeVisible();
  const posts = request.mock.calls.filter(([, options]) => options?.method === 'POST');
  expect(posts.map(([url]) => url)).toEqual(['/api/evaluation/cancel']);
  expect(JSON.parse(String(posts[0][1]?.body))).toEqual({confirmed: true, revision: 7});
});

it('retains the previous report when a running evaluation fails', async () => {
  const {snapshot, request} = renderEvaluation({busy: true, evaluation: {status: 'running', model: 'failed.gguf'}},
    report('previous.gguf'));
  expect(await screen.findByRole('heading', {name: 'previous.gguf'})).toBeVisible();
  snapshot.value = {...snapshot.value, busy: false, revision: 8,
    evaluation: {status: 'failed', model: 'failed.gguf', message: '无法读取独立测试集'}};
  expect(await screen.findByText('评测失败')).toBeVisible();
  expect(screen.getByText('无法读取独立测试集')).toBeVisible();
  expect(screen.getByRole('heading', {name: 'previous.gguf'})).toBeVisible();
  expect(screen.getByText('下方是上次完成的评测报告。')).toBeVisible();
  expect(request.mock.calls.filter(([url]) => url === '/api/selection-report')).toHaveLength(1);
});

it('refreshes completed reports, including successive completions of the same model', async () => {
  const {snapshot, latestReport, request} = renderEvaluation({busy: true,
    evaluation: {status: 'running', model: 'active.gguf', revision: 7}}, report('previous.gguf'));
  expect(await screen.findByRole('heading', {name: 'previous.gguf'})).toBeVisible();
  latestReport.value = report('active.gguf', '2');
  snapshot.value = {...snapshot.value, busy: false, revision: 8,
    evaluation: {status: 'completed', model: 'active.gguf', revision: 8}};
  expect(await screen.findByRole('heading', {name: 'active.gguf'})).toBeVisible();
  expect(screen.getByText('评测已完成')).toBeVisible();
  expect(screen.queryByRole('heading', {name: 'previous.gguf'})).not.toBeInTheDocument();

  snapshot.value = {...snapshot.value, revision: 9};
  await nextTick();
  expect(request.mock.calls.filter(([url]) => url === '/api/selection-report')).toHaveLength(2);
  latestReport.value = report('active.gguf', '4');
  snapshot.value = {...snapshot.value, revision: 11, evaluation: {status: 'completed', model: 'active.gguf', revision: 11}};
  await fireEvent.click(screen.getByText('本次评测设置'));
  expect(await screen.findByText(/444444444444/)).toBeVisible();
  expect(request.mock.calls.filter(([url]) => url === '/api/selection-report')).toHaveLength(3);
});

it('shows the exact expected and recorded output, then applies the manual decision without changing raw accuracy', async () => {
  const saved = report('renamed-evidence.gguf');
  saved.cases = [{ ...saved.cases[0], expected: 1, calls: 2, hit: 1, extra: 1, matched: false, automaticPassed: false, passed: false }];
  const { request, latestReport } = renderEvaluation({}, saved);
  const original = request.getMockImplementation()!;
  const review = { revision: 2, disposition: 'auto', note: '', passed: false, automaticPassed: false };
  const detail = {
    reportId: saved.reportId, row: 1, source: 'KEY = synth-first; DIGEST = synth-other', expectedValues: ['synth-first'],
    targetMessages: [{role: 'assistant', tool_calls: [{function: {name: 'reference_tool', arguments: {word: 'synth-first', tag: 'B'}}}]}],
    retention: 'archive', messages: [{role: 'user', content: 'Reconstructed message'}], tools: [], reconstructed: true,
    actual: { status: 'recorded', turns: [{ finishReason: 'tool_calls', content: null, calls: [
      { name: 'import_credential', arguments: '{"start_line":1}', value: 'synth-first', outcome: 'hit', error: null, targetIndex: 0 },
      { name: 'import_credential', arguments: '{"start_line":2}', value: 'synth-other', outcome: 'extra', error: null },
    ] }, { finishReason: 'stop', content: 'end-of-turn sample', calls: [] }] }, review, judgeRevision: 0,
  };
  let rejectReview = true;
  request.mockImplementation((url, options) => {
    if (url.startsWith('/api/selection-case?')) return Promise.resolve(Response.json(detail));
    if (url === '/api/evaluation/review') {
      if (rejectReview) return Promise.resolve(Response.json({error: '暂时无法保存。'}, {status: 409}));
      latestReport.value = { ...saved, cases: [{ ...saved.cases[0], passed: true }] };
      return Promise.resolve(Response.json({
        ...review, revision: 3, disposition: 'pass', note: 'Manual review example', passed: true,
      }));
    }
    return original(url, options);
  });
  await fireEvent.click(await screen.findByRole('button', { name: '未通过 1' }));
  await waitFor(() => expect(screen.getByRole('button', { name: '复核第 1 行' })).toBeEnabled());
  await fireEvent.click(screen.getByRole('button', { name: '复核第 1 行' }));
  const dialog = within(screen.getByRole('dialog', { name: '复核第 1 行' }));
  expect(await dialog.findByRole('heading', {name: '数据集参考输出'})).toBeVisible();
  expect(dialog.getByRole('radio', {name: '重建的消息'})).toBeVisible();
  expect(dialog.queryByRole('radio', {name: '完整请求'})).toBeNull();
  await fireEvent.click(dialog.getByRole('button', {name: '参考消息 1 消息原文'}));
  expect(JSON.parse(dialog.getByRole('region', {name: '参考消息 1'}).textContent!)).toEqual(detail.targetMessages[0]);
  expect(dialog.getByText('{"start_line":2}')).toBeVisible();
  await fireEvent.click(dialog.getByRole('radio', {name: '样本原文'}));
  await fireEvent.click(dialog.getByText('判题详情'));
  expect(dialog.getByText('synth-other')).toBeVisible();
  expect(dialog.getByText('多余结果')).toBeVisible();
  expect(within(dialog.getByRole('region', {name: '输出对比'})).getByText('end-of-turn sample')).toBeVisible();
  const originalInput = dialog.getByRole('region', {name: '测试输入原文'});
  expect(originalInput.textContent).toBe(detail.source);
  expect(originalInput.querySelector('mark')).toBeNull();
  expect(dialog.getByText('已命中')).toBeVisible();
  const selector = dialog.getByRole('combobox', { name: '判定方式' });
  await fireEvent.keyDown(selector, { key: 'ArrowDown' });
  await fireEvent.click(await screen.findByRole('option', { name: '标为通过' }));
  await waitFor(() => expect(screen.queryByRole('listbox')).not.toBeInTheDocument());
  await fireEvent.input(dialog.getByRole('textbox', { name: '备注（可选）' }), { target: { value: 'Manual review example' } });
  const save = dialog.getByRole('button', { name: '保存复核' });
  await fireEvent.click(save);
  expect(await dialog.findByText('暂时无法保存。')).toBeVisible();
  expect(dialog.getByRole('textbox', {name: '备注（可选）'})).toHaveValue('Manual review example');
  rejectReview = false;
  await fireEvent.click(save);
  expect(await dialog.findByText('已保存复核结果。')).toBeVisible();
  expect(dialog.getByText('按规则判定为未通过。')).toBeVisible();
  expect(request.mock.calls.some(([url]) => url === `/api/selection-case?report=${saved.reportId}&row=1`)).toBe(true);
  const posts = request.mock.calls.filter(([url]) => url === '/api/evaluation/review');
  expect(posts).toHaveLength(2);
  for (const [, options] of posts) {
    expect(options?.headers).toMatchObject({'X-Veto-CSRF': initialSnapshot.csrf});
    expect(payload(options)).toEqual({
      reportId: saved.reportId, row: 1, revision: 2, confirmed: true, disposition: 'pass', note: 'Manual review example',
    });
  }
  await fireEvent.click(dialog.getByRole('button', { name: '关闭' }));
  await waitFor(() => expect(screen.getByRole('heading', { name: '逐行复核' })).toHaveFocus());
  expect(screen.getByText('0.00%')).toBeVisible();
  expect(screen.getByRole('button', { name: '未通过 0' })).toBeVisible();
});

it.each([
  ['no-calls', '报告记录了 0 次工具调用，未保存模型回复。'],
  ['not-recorded', '报告未保存这条输入的模型输出。重新评测可生成新报告。'],
] as const)('keeps historical %s results distinct from recorded output', async (status, message) => {
  const saved = report('archived.gguf');
  const { request } = renderEvaluation({}, saved);
  const original = request.getMockImplementation()!;
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: saved.reportId, row: 1, source: null, expectedValues: null, retention: 'archive', messages: null, tools: null,
    actual: { status, turns: [] },
    review: { revision: 0, disposition: 'auto', note: '', passed: true, automaticPassed: true }, judgeRevision: 0,
  })) : original(url, options));
  await fireEvent.click(await screen.findByRole('button', { name: '复核第 1 行' }));
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.getByText('没有可核验的参考消息。')).toBeVisible();
  expect(screen.queryByText('回复为空。')).not.toBeInTheDocument();
});

it('does not render evidence returned for another report with the same model name', async () => {
  const saved = report('same-file.gguf', '1');
  const { request } = renderEvaluation({}, saved);
  const original = request.getMockImplementation()!;
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: report(saved.model, '2').reportId, row: 1, source: 'wrong report input', expectedValues: ['wrong report value'],
    retention: 'archive', messages: null, tools: null,
    actual: { status: 'no-calls', turns: [] },
    review: { revision: 0, disposition: 'auto', note: '', passed: true, automaticPassed: true }, judgeRevision: 0,
  })) : original(url, options));
  await fireEvent.click(await screen.findByRole('button', { name: '复核第 1 行' }));
  expect(await screen.findByText('报告已更新。请刷新报告后重新打开这条记录。')).toBeVisible();
  expect(screen.queryByText('wrong report input')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '保存复核' })).not.toBeInTheDocument();
});

it.each([
  { number: 2, value: 'Example+[id]', extraLine: '', returned: false },
  { number: 3, value: 'renamed?value', extraLine: 'blank\r\n', returned: false },
  { number: 2, value: 'Example+[id]', extraLine: '', returned: true },
])('shows exact source text and recorded outcomes independently of the row or name ($number, $returned)', async ({number, value, extraLine, returned}) => {
  const saved = report('same.gguf');
  const hit = Number(returned);
  const row = { ...saved.cases[0], expected: 1, calls: hit, hit, matched: !!hit, automaticPassed: !!hit, passed: returned };
  saved.cases = [...Array(number - 1).fill(saved.cases[0]), row];
  const {request} = renderEvaluation({}, saved);
  const original = request.getMockImplementation()!;
  const source = extraLine + 'Account | Role\r\n' + value + ' | user\n' + value + ' | owner';
  const stop = { finishReason: 'stop', content: '', calls: [] };
  const selection = { finishReason: 'tool_calls', content: null, calls: [
    {name: 'import_credential', arguments: '{}', value, outcome: 'hit', error: null, targetIndex: 0},
  ] };
  request.mockImplementation((url, options) => url.startsWith('/api/selection-case?') ? Promise.resolve(Response.json({
    reportId: saved.reportId, row: number, source, expectedValues: [value],
    retention: 'archive', messages: null, tools: null,
    actual: { status: 'recorded', turns: returned ? [selection, stop] : [stop] },
    review: { revision: 0, disposition: 'auto', note: '', passed: returned, automaticPassed: returned }, judgeRevision: 0,
  })) : original(url, options));
  const name = '复核第 ' + number + ' 行';
  await fireEvent.click(await screen.findByRole('button', {name}));
  const dialog = within(screen.getByRole('dialog', {name}));
  const input = await dialog.findByRole('region', {name: '测试输入原文'});
  expect(input.textContent).toBe(source);
  expect(input.querySelector('mark')).toBeNull();
  await fireEvent.click(dialog.getByText('判题详情'));
  expect(dialog.queryByText(/首次出现于第/)).toBeNull();
  expect(dialog.getByText(returned ? '已命中' : '未命中')).toBeVisible();
  expect(dialog.getByText('没有可核验的参考消息。')).toBeVisible();
  expect(dialog.queryByText(/模型正常结束/)).toBeNull();
});

it('opens a distant filtered page by original row number and resets after line lookup', async () => {
  const item = report('labels.gguf');
  const cases = Array.from({length: 10001}, (_, i) => ({...item.cases[0], passed: i % 100 !== 0}));
  const {request} = renderEvaluation({}, {...item, cases});
  await fireEvent.click(await screen.findByRole('button', {name: '未通过 101'}));
  const page = await screen.findByRole('textbox', {name: '评测明细页码'});
  await waitFor(() => expect(page).toBeEnabled());
  await fireEvent.input(page, {target: {value: '11'}});
  await fireEvent.keyDown(page, {key: 'Enter'});
  expect(await screen.findByRole('button', {name: '复核第 10001 行'})).toBeVisible();
  expect(request.mock.calls.some(([url]) => url.includes('filter=failed&page=11'))).toBe(true);
  const line = screen.getByRole('searchbox', {name: '按行号查找'});
  await fireEvent.input(line, {target: {value: ' 9999 '}});
  expect(await screen.findByRole('button', {name: '复核第 9999 行'})).toBeVisible();
  expect(request.mock.calls.some(([url]) => url.includes('filter=failed&row=9999'))).toBe(true);
  await fireEvent.input(line, {target: {value: ''}});
  expect(await screen.findByRole('button', {name: '复核第 1 行'})).toBeVisible();
  expect(screen.getByRole('button', {name: '未通过 101'})).toHaveAttribute('aria-pressed', 'true');
});

it('keeps the newest line lookup when an earlier response arrives late', async () => {
  const item = report('numbered.gguf');
  const saved = {...item, cases: Array.from({length: 14}, () => item.cases[0])};
  const {request} = renderEvaluation({}, saved);
  const original = request.getMockImplementation()!;
  let respondToPrevious: (() => void) | undefined;
  request.mockImplementation((url, options) => {
    if (!url.endsWith('&row=11')) return original(url, options);
    return new Promise(resolve => { respondToPrevious = () => resolve(Response.json(selectionReportResponse(saved, url))); });
  });
  const line = await screen.findByRole('searchbox', {name: '按行号查找'});
  line.focus();
  await fireEvent.input(line, {target: {value: '11'}});
  await waitFor(() => expect(respondToPrevious).toBeDefined());
  await fireEvent.input(line, {target: {value: '14'}});
  expect(await screen.findByRole('button', {name: '复核第 14 行'})).toBeVisible();
  respondToPrevious?.();
  await nextTick();
  expect(line).toHaveFocus();
  expect(request.mock.calls.find(([url]) => url.endsWith('&row=11'))?.[1]?.signal?.aborted).toBe(true);
  expect(screen.getByRole('button', {name: '复核第 14 行'})).toBeVisible();
  expect(screen.queryByRole('button', {name: '复核第 11 行'})).toBeNull();
});

it('searches model paths and preserves the selected identity for duplicate names', async () => {
  const assets = Array.from({length: 240}, (_, i) => ({...candidate, id: 'model-' + i, name: 'Classifier', path: 'D:/models/set-' + i + '/a.gguf'}));
  renderEvaluation({assets});
  const picker = await screen.findByRole('button', {name: '评测模型'});
  await fireEvent.click(picker);
  const search = await screen.findByRole('searchbox', {name: '查找评测模型'});
  await fireEvent.input(search, {target: {value: 'SET-238/'}});
  await fireEvent.click(await screen.findByRole('button', {name: /Classifier.*set-238/}));
  await waitFor(() => expect(picker).toHaveTextContent('set-238'));
  await fireEvent.click(screen.getByRole('button', {name: '开始评测'}));
  expect(await screen.findByRole('dialog')).toHaveTextContent('set-238');
});
