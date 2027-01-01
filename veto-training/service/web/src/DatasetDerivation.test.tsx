import { afterEach, expect, it, vi } from 'vitest';
import { computed, defineComponent, nextTick, provide, shallowRef } from 'vue';
import DatasetPage from './DatasetPage';
import type { Dataset } from './api';
import { refreshPages } from './browse';
import { fixtureState, mockRecords, type FixtureSnapshot } from './recordFixtures';
import { cleanup, fireEvent, render, screen, waitFor, within } from './test-utils';

const source: Dataset = {id: 'existing-tool-data', name: 'Archived-looking name', format: 'native_tools', revision: 3};
const sample = {system: 'Original system\n\nNew instructions', user: '\nExact payload\n', counts: {train: 12, validation: 3, test: 7}};
const initial: FixtureSnapshot = {revision: 6, csrf: 'trainer-test', busy: false, stopping: false, backendUrl: '', profiles: [],
  runs: [], assets: [], templates: [], datasets: [source]};

function setup(dataset: Dataset = source, total = 0) {
  const snapshot = shallowRef({...initial, datasets: [dataset]});
  const records = mockRecords(() => snapshot.value);
  const refresh = vi.fn(async () => {});
  const request = vi.fn(async (url: string, options?: RequestInit) => {
    const managed = snapshot.value.datasets.find(item => url.startsWith(`/api/datasets/${item.id}/`));
    if (managed && url.endsWith('/browse')) return Response.json({rows: [], total, counts: {...sample.counts, test: 5}, disabled: 2, revision: managed.revision});
    if (managed && url.endsWith('/tool_groups')) {
      return Response.json({items: [], count: 0, total: 0, page: 1, size: 6, selected: null, selectedPage: null,
        revision: managed.revision, referenceCount: 0, activeJob: null});
    }
    if (url.endsWith('/derive_preview')) return Response.json(sample);
    if (url.endsWith('/derive')) return Response.json({id: 'independent-copy', revision: 0});
    throw new Error(`Unexpected request ${url} ${options?.method}`);
  });
  vi.stubGlobal('fetch', request);
  const Page = defineComponent(() => {
    provide(refreshPages, computed(() => snapshot.value.revision));
    return () => <DatasetPage snapshot={fixtureState(snapshot.value)} onRefresh={refresh} disabled={false}/>;
  });
  render(<Page/>);
  return {snapshot, refresh, request, records};
}

async function openDerivation() {
  await fireEvent.click(await screen.findByRole('button', {name: source.name}));
  const trigger = await screen.findByRole('button', {name: '创建数据集副本'});
  await waitFor(() => expect(trigger).toBeEnabled());
  await fireEvent.click(trigger);
  return within(screen.getByRole('dialog', {name: '创建数据集副本'}));
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it.each([0, 20, 21])('shows file pagination only when another page exists (%i files)', async total => {
  setup(source, total);
  await fireEvent.click(await screen.findByRole('button', {name: source.name}));
  await waitFor(() => expect(screen.getByRole('button', {name: '创建数据集副本'})).toBeEnabled());
  const next = screen.queryByRole('button', {name: '下一页'});
  if (total <= 20) expect(next).toBeNull();
  else expect(next).toBeEnabled();
});

it.each([{format: 'instruction', archived: false}, {format: 'native_tools', archived: true}])(
  'only offers derivation for active native tools ($format, $archived)', async properties => {
    setup({...source, ...properties});
    if (properties.archived) await fireEvent.click(await screen.findByRole('button', {name: '查看归档'}));
    await fireEvent.click(await screen.findByRole('button', {name: source.name}));
    await screen.findByRole('heading', {name: source.name});
    expect(screen.queryByRole('button', {name: '创建数据集副本'})).not.toBeInTheDocument();
  },
);

it('previews exact template whitespace, invalidates edited settings, and selects the newly created copy after refresh', async () => {
  const {snapshot, request, refresh} = setup();
  const dialog = await openDerivation();
  const template = dialog.getByRole('textbox', {name: '原用户消息模板'});
  const instruction = dialog.getByRole('textbox', {name: '追加的系统指令'});
  const name = dialog.getByRole('textbox', {name: '副本名称'});
  const preview = dialog.getByRole('button', {name: '预览副本'});
  const create = dialog.getByRole('button', {name: '创建副本'});
  expect(template).toHaveValue('{{input}}');
  expect(create).toBeDisabled();

  await fireEvent.input(name, {target: {value: 'Candidate A'}});
  await fireEvent.input(instruction, {target: {value: 'New instructions\n'}});
  await fireEvent.input(template, {target: {value: '{{input}}\n{{input}}'}});
  await fireEvent.click(preview);
  expect(dialog.getByText('原模板须恰好包含一个 {{input}}。')).toBeVisible();
  expect(request.mock.calls.some(([url]) => url.endsWith('/derive_preview'))).toBe(false);

  const exactTemplate = '\nPrefix\n{{input}}\nSuffix\n';
  await fireEvent.input(template, {target: {value: exactTemplate}});
  await fireEvent.click(preview);
  expect(await dialog.findByRole('heading', {name: '首条派生样本'})).toBeVisible();
  expect(dialog.getByText('12 条').previousElementSibling).toHaveTextContent('训练集');
  expect(dialog.getByText('3 条').previousElementSibling).toHaveTextContent('验证集');
  expect(dialog.getByText('7 条').previousElementSibling).toHaveTextContent('测试集');
  expect(dialog.getByRole('region', {name: '系统消息'}).textContent).toBe(sample.system);
  expect(dialog.getByRole('region', {name: '用户消息'}).textContent).toBe(sample.user);
  expect(create).toBeEnabled();

  const copy = {...source, id: 'independent-copy', name: 'Candidate B', revision: 0};
  await fireEvent.input(name, {target: {value: copy.name}});
  expect(create).toBeDisabled();
  expect(dialog.queryByRole('heading', {name: '首条派生样本'})).not.toBeInTheDocument();
  await fireEvent.click(preview);
  await waitFor(() => expect(create).toBeEnabled());
  refresh.mockImplementation(async () => { snapshot.value = {...snapshot.value, revision: 7, datasets: [source, copy]}; });
  await fireEvent.click(create);

  const heading = await screen.findByRole('heading', {name: copy.name});
  await waitFor(() => expect(heading).toHaveFocus());
  expect(refresh).toHaveBeenCalledTimes(1);
  const operations = request.mock.calls.filter(([url]) => /\/derive(?:_preview)?$/.test(url)).map(([url, options]) =>
    [url, JSON.parse(String(options?.body))]);
  const config = {revision: 6, datasetRevision: 3, template: exactTemplate, instruction: 'New instructions\n'};
  const endpoint = `/api/datasets/${source.id}`;
  expect(operations).toEqual([[`${endpoint}/derive_preview`, config], [`${endpoint}/derive_preview`, config],
    [`${endpoint}/derive`, {...config, name: copy.name}]]);
  await waitFor(() => expect(request.mock.calls.some(([url]) => url === `/api/datasets/${copy.id}/tool_groups`)).toBe(true));
});

it('rejects a preview that completed after its source revision changed', async () => {
  const {snapshot, request, records} = setup();
  const original = request.getMockImplementation()!;
  let resolvePreview: ((result: Response) => void) | undefined;
  request.mockImplementation((url, options) => url.endsWith('/derive_preview') ?
    new Promise<Response>(resolve => { resolvePreview = resolve; }) : original(url, options));
  const dialog = await openDerivation();
  await fireEvent.input(dialog.getByRole('textbox', {name: '副本名称'}), {target: {value: 'Current candidate'}});
  await fireEvent.input(dialog.getByRole('textbox', {name: '追加的系统指令'}), {target: {value: 'New behavior'}});
  await fireEvent.click(dialog.getByRole('button', {name: '预览副本'}));
  expect(resolvePreview).toBeDefined();
  const readCount = records.mock.calls.length;
  snapshot.value = {...snapshot.value, revision: 7, datasets: [{...source, revision: 4}]};
  await waitFor(() => expect(records.mock.calls.slice(readCount).some(([query]) =>
    query.kind === 'datasets' && query.selected === source.id)).toBe(true));
  await nextTick();
  resolvePreview?.(Response.json(sample));

  expect(await dialog.findByText('源数据集已更新，请重新预览。')).toBeVisible();
  expect(dialog.getByRole('button', {name: '创建副本'})).toBeDisabled();
  expect(dialog.queryByRole('heading', {name: '首条派生样本'})).not.toBeInTheDocument();
});
