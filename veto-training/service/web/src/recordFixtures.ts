import { vi } from 'vitest';
import { active, status, type Asset, type Dataset, type Download, type Profile, type QualityMetric,
  type QualityReport, type Run, type Settings, type Snapshot, type TrainingReport } from './api';
import type { EvaluationDataset, EvaluationPlan } from './evaluationApi';
import * as pageApi from './pageApi';
import type { PageQuery, RecordPage } from './pageApi';

type FixtureProfile = Omit<Profile, 'active' | 'datasetArchived' | 'duplicateName'>;
type FixtureAsset = Omit<Asset, 'taskCount' | 'runCount' | 'duplicateName'> & {tasks: string[]; runs: string[]};
export type FixtureQuality = Omit<QualityReport, 'metricCount' | 'hasBaseline'> & {
  exported?: readonly QualityMetric[]; baseline?: readonly QualityMetric[];
};
type Validation = {step: number; epoch: number; loss: number};
type FixtureTraining = Omit<TrainingReport, 'validationCount'> & {validations: readonly Validation[]};
export type FixtureRun = Omit<Run, 'checkpointsCount' | 'artifactsCount' | 'unavailableArtifactsCount' | 'trainingReport' | 'qualityReport'> & {
  checkpoints: string[]; artifacts?: string[]; unavailableArtifacts?: string[];
  trainingReport?: FixtureTraining | null; qualityReport?: FixtureQuality | {status: 'invalid' | 'unavailable'} | null;
};
export type FixtureSnapshot = Pick<Snapshot, 'revision' | 'csrf' | 'busy' | 'stopping' | 'backendUrl' | 'capacity' |
  'storage' | 'reserveBytes' | 'backend' | 'frontend' | 'evaluation'> & {
  profiles: FixtureProfile[]; runs: FixtureRun[]; assets: FixtureAsset[]; datasets?: Dataset[]; downloads?: Download[];
  templates: {id: string; name: string; settings: Settings}[];
};
export type EvaluationCatalog = {
  plans: EvaluationPlan[]; datasets: EvaluationDataset[];
  reports: { reportId: string; model: string; name: string; rows: number }[];
};
type FixtureCatalog = EvaluationCatalog & {latestReportId?: string};
const emptyCatalog: FixtureCatalog = {plans: [], datasets: [], reports: []};
const downloadLabels: Record<string, string> = {discovering: '读取模型信息', downloading: '下载中', paused: '已暂停',
  failed: '下载失败', completed: '已下载'};
const activeDownload = ({status}: Download) => status === 'discovering' || status === 'downloading';

export function fixtureState({profiles, runs, assets, datasets, downloads, templates, ...state}: FixtureSnapshot): Snapshot {
  return {...state, runCount: runs.length, activeDownload: downloads?.find(activeDownload) ?? null};
}

export function summarizeRun({checkpoints, artifacts = [], unavailableArtifacts = [], trainingReport, qualityReport, ...run}: FixtureRun): Run {
  const summary: Run = {...run, checkpointsCount: checkpoints.length, artifactsCount: artifacts.length,
    unavailableArtifactsCount: unavailableArtifacts.length, trainingReport: null, qualityReport: null};
  if (trainingReport) {
    const {validations, ...training} = trainingReport;
    summary.trainingReport = {...training, validationCount: validations.length};
  }
  if (qualityReport && 'model' in qualityReport) {
    const {exported, baseline, ...quality} = qualityReport;
    summary.qualityReport = {...quality, metricCount: exported?.length ?? 0, hasBaseline: baseline !== undefined};
  } else summary.qualityReport = qualityReport;
  return summary;
}

function paginate<Row, Item>(rows: readonly Row[], request: PageQuery, key: (row: Row) => string,
  search: (row: Row) => readonly unknown[], project: (row: Row) => Item): RecordPage<Item> {
  const size = 6;
  const query = request.q?.trim().toLowerCase();
  const index = request.selected ? rows.findIndex(row => key(row) === request.selected) : -1;
  const matches = query ? rows.filter(row => search(row).some(value => value != null && String(value).toLowerCase().includes(query))) : rows;
  const page = Math.min(request.page ?? 1, Math.max(1, Math.ceil(matches.length / size)));
  return {items: matches.slice((page - 1) * size, page * size).map(project), count: rows.length, total: matches.length,
    page, size, selected: index < 0 ? null : project(rows[index]), selectedPage: index < 0 ? null : Math.floor(index / size) + 1};
}

function named<Row extends {id: string; name: string}, Item extends object>(rows: readonly Row[], request: PageQuery,
  project: (row: Row) => Item, search: (row: Row) => readonly unknown[] = row => [row.name, row.id]) {
  const names = new Map<string, number>();
  for (const {name} of rows) names.set(name, (names.get(name) ?? 0) + 1);
  return paginate(rows, request, row => row.id, search, row => ({...project(row),
    ...(names.get(row.name)! > 1 ? {duplicateName: true} : {})}));
}

const unchanged = <T,>(value: T) => value;
const strings = (values: readonly string[], request: PageQuery) => paginate(values, request, unchanged, value => [value], unchanged);
const sortNames = ({id, name}: {id: string; name: string}, other: {id: string; name: string}) =>
  name.localeCompare(other.name, 'en', {numeric: true, sensitivity: 'base'}) || id.localeCompare(other.id, 'en');
const normalizePath = (path: string) => path.replaceAll('\\', '/');

function fixturePage(state: FixtureSnapshot, catalog: FixtureCatalog, query: PageQuery): RecordPage<unknown> {
  const {kind, owner, archived = false} = query;
  const datasets = state.datasets ?? [];
  const currentDatasets = datasets.filter(row => !row.archived);
  const model = state.assets.find(row => row.kind === 'model' && row.id === owner);
  const run = state.runs.find(row => row.id === owner);
  switch (kind) {
    case 'profiles': return named(state.profiles.filter(row => row.enabled), query, row => ({...row,
      active: state.runs.some(run => run.profile === row.id && active.has(run.status)),
      datasetArchived: datasets.some(dataset => dataset.id === row.datasetId && dataset.archived)}));
    case 'templates': return named(state.templates, query, row => {
      const compatible = currentDatasets.filter(dataset => dataset.format === row.settings['prompt.format']);
      return {...row, defaultDataset: compatible.length === 1 ? compatible[0] : null};
    });
    case 'runs':
    case 'modelRuns': {
      const rows = state.runs.filter(row => kind === 'runs' ? !!row.archived === archived : model?.runs.includes(row.id)).reverse();
      return paginate(rows, query, row => row.id,
        row => [row.name ?? state.profiles.find(profile => profile.id === row.profile)?.name, row.profile, row.id, row.status, status[row.status]],
        summarizeRun);
    }
    case 'downloads': return paginate((state.downloads ?? []).filter(row => !activeDownload(row)), query,
      row => row.id, row => [row.id, row.repo, row.status, downloadLabels[row.status]], unchanged);
    case 'models': return named(state.assets.filter(row => row.kind === 'model'), query, ({tasks, runs, ...row}) =>
      ({...row, taskCount: tasks.length, runCount: runs.length}), row => [row.name, row.path, row.id]);
    case 'trainingModels':
    case 'evaluationModels': {
      const rows = state.assets.filter(row => row.kind === 'model' && row.available &&
        row.format === (kind === 'trainingModels' ? 'huggingface' : 'gguf'));
      const path = kind === 'trainingModels' && query.selected ? normalizePath(query.selected) : undefined;
      const selected = rows.find(row => row.id === query.selected || normalizePath(row.path) === path)?.id;
      return named(rows, {...query, selected}, unchanged, row => [row.name, row.path, row.id]);
    }
    case 'modelTasks': return strings(model?.tasks ?? [], query);
    case 'paths': return strings(state.assets.filter(row => row.kind === 'dataset').map(row => row.path), query);
    case 'datasets': return named(datasets.filter(row => !!row.archived === archived).sort(sortNames), query, unchanged);
    case 'evaluationDatasets': {
      const rows = [...catalog.datasets].sort(sortNames);
      const result = {...named(rows, query, unchanged),
        defaultDataset: rows.find(row => Object.values(row.counts).some(count => count > 0)) ?? rows[0] ?? null};
      return result;
    }
    case 'plans': return named(catalog.plans, query, unchanged);
    case 'reports': return {...paginate(catalog.reports, query, row => row.reportId,
      row => [row.reportId, row.model, row.name, row.rows], unchanged),
      latestReportId: catalog.latestReportId ?? catalog.reports[0]?.reportId};
    case 'artifacts': return strings(run?.artifacts ?? [], query);
    case 'unavailableArtifacts': return strings(run?.unavailableArtifacts ?? [], query);
    case 'checkpoints': return strings(run?.checkpoints ?? [], query);
    case 'validations': return paginate(run?.trainingReport?.validations ?? [], query,
      row => String(row.step), row => [row.step, row.epoch], unchanged);
    case 'metrics': {
      const quality = run?.qualityReport;
      const report = quality && 'model' in quality ? quality : undefined;
      const baseline = new Map(report?.baseline?.map(metric => [metric.label, metric]));
      return paginate(report?.exported ?? [], query, row => row.label, row => [row.label],
        row => ({...row, baseline: baseline.get(row.label) ?? null}));
    }
    default: throw new Error(`Unexpected record collection ${kind}`);
  }
}

export function mockRecords(state: () => FixtureSnapshot, catalog: () => FixtureCatalog = () => emptyCatalog) {
  return vi.spyOn(pageApi, 'readPage').mockImplementation(async query => fixturePage(state(), catalog(), query));
}
