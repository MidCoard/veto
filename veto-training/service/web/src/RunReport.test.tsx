import { cleanup, fireEvent, render, screen } from './test-utils';
import { afterEach, expect, it, vi } from 'vitest';
import RunReport from './RunReport';
import { mockRecords, summarizeRun, type FixtureQuality, type FixtureRun } from './recordFixtures';

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const run: FixtureRun = {
  id: 'test', profile: 'dictation', status: 'completed', updated: '2026-11-19',
  output: 'output', progress: { completed_step: 1313 }, checkpoints: [],
};
const quality: FixtureQuality = {
  status: 'completed', model: 'test.gguf', completed: 200, total: 200,
  exported: [{ label: '样本召回率', unit: 'rate', value: .086, warning: false },
    { label: '错别字', unit: 'count', value: 67, warning: true }],
  baseline: [{ label: '样本召回率', unit: 'rate', value: .4, warning: false },
    { label: '错别字', unit: 'count', value: 5, warning: false }],
};

function renderReport(fixture: FixtureRun) {
  mockRecords(() => ({revision: 1, csrf: 'trainer-test', busy: false, stopping: false, backendUrl: '',
    profiles: [], templates: [], assets: [], runs: [fixture]}));
  render(<RunReport run={summarizeRun(fixture)} />);
}

it('identifies evaluated weights and warns about unavailable files and flagged metrics', async () => {
  renderReport({ ...run, qualityReport: quality, unavailableArtifacts: ['missing.gguf'] });
  expect(screen.getByText('test.gguf')).toBeVisible();
  expect(await screen.findByText(/missing\.gguf/)).toBeVisible();
  expect(await screen.findByRole('row', { name: /错别字 67 预警 5/ })).toBeVisible();
  expect(await screen.findByRole('row', { name: /样本召回率 8.6% 40%/ })).toBeVisible();
});

it.each([['invalid', /无法读取评估报告/], ['unavailable', /对应的模型不可用/]] as const)(
  'distinguishes %s evidence from absent evidence', (status, message) => {
    renderReport({ ...run, qualityReport: { status } });
    expect(screen.getByText(message)).toBeVisible();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  },
);

it('shows only the exported metrics after an interrupted comparison', async () => {
  renderReport({ ...run, qualityReport: {
    ...quality, status: 'failed', completed: 100, baseline: undefined,
  } });
  expect(screen.getByText(/基座对照中断/)).toBeVisible();
  expect(await screen.findByText('8.6%')).toBeVisible();
  expect(screen.queryByRole('columnheader', { name: '基座模型' })).not.toBeInTheDocument();
});

it('keeps units and baseline values paired by label across metric search and pagination', async () => {
  const exported = Array.from({length: 118}, (_, value) => ({
    label: 'Metric ' + value, unit: 'count' as const, value, warning: false,
  }));
  const baseline = exported.map(item => ({...item, value: item.value + 100})).reverse();
  renderReport({...run, qualityReport: {...quality, exported, baseline}});
  expect(await screen.findByText('Metric 0')).toBeVisible();
  expect(screen.queryByText('Metric 117')).toBeNull();
  await fireEvent.input(screen.getByRole('searchbox', {name: '查找评估指标'}), {target: {value: 'metric 117'}});
  expect(await screen.findByRole('row', {name: 'Metric 117 117 217'})).toBeVisible();
});
