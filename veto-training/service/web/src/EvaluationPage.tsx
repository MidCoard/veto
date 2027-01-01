import CatalogSelect from './CatalogSelect';
import { effectiveJudge, replayEnabled, rules, type ArchiveRules, type Comparison, type Unmet } from './evaluationRules';
import TrainerDisclosure from './TrainerDisclosure';
import { evaluationCode } from './EvaluationCode';
import { computed, defineComponent, ref, shallowRef, onMounted, onBeforeUnmount, watch, type PropType } from 'vue';
import { FAlert, FButton, FDialog, FInput, FProgress, FSpinner, FTag } from '@focess/ui';
import { action, ApiError, type Asset, type Snapshot } from './api';
import { RecordPager } from './recordList';
import { optionFacts } from './optionFacts';
import EvaluationReview, { type Review, type Editor } from './EvaluationReview';
import EvaluationPlanEditor from './EvaluationPlanEditor';
import { defaultPlan, evaluationGet, judgeNames, savedDetailsNote, splitNames, temporaryDetailsNote, toolNames, type EvaluationCatalog,
  type EvaluationPlan, type EvaluationPreview } from './evaluationApi';

type Case = {
  expected: number; calls: number; hit: number;
  extra: number; duplicate: number; invalid: number; completed: boolean;
  rangeErrors: number; checkErrors: number; passed: boolean;
  compared?: boolean;
  matched: boolean; automaticPassed: boolean; unmet: Unmet[];
};
type Report = {
  status: 'completed'; model: string; modelSha256: string; datasetSha256: string;
  judge: string; reportId: string; judgeRevision: number; cases: Case[];
  evidence?: boolean;
  historicalJudge?: Record<string, unknown>;
} & ({plan: EvaluationPlan} | {
  plan?: undefined;
  archiveRules?: ArchiveRules;
});
type Result = Report | {status: 'missing' | 'invalid' | 'offline'};
type Confirmation = {revision: number} & ({kind: 'start'; asset: Asset; plan: EvaluationPlan; datasetName: string} | {kind: 'cancel'; model?: string});
type ModelOption = {value: string; label: string; path: string};
type ReportOption = {name: string; latest: boolean; model: string; rows: string; shortId: string};

function reportLabel(option: ReportOption, compact: boolean) {
  return <span class="option-facts">
    <span>{option.name}</span>{' '}{option.latest && <span class="muted">最新</span>}{' '}
    {!compact && <><span translate="no">{option.model}</span>{' '}<span class="muted fact-count">{option.rows}</span>{' '}</>}
    <span class="muted" translate="no">{option.shortId}</span>
  </span>;
}

type RowFilter = {name: string; alwaysVisible?: boolean; match: (row: Case, index: number) => boolean};
const filters: RowFilter[] = [
  {name: '全部', alwaysVisible: true, match: () => true},
  {name: '未通过', alwaysVisible: true, match: (row: Case) => !row.passed},
  {name: '未命中', match: (row: Case) => row.compared !== false && row.hit < row.expected},
  {name: '多余结果', match: (row: Case) => row.extra > 0},
  {name: '无效结果', match: (row: Case) => row.invalid > 0},
  {name: '重复结果', match: (row: Case) => row.duplicate > 0},
  {name: '未正常结束', match: (row: Case) => !row.completed},
];
const pageSize = 10;

const percent = new Intl.NumberFormat('zh-CN', {style:'percent',minimumFractionDigits:2,maximumFractionDigits:2});
function sameSettings(a: Record<string, unknown>, b: Record<string, unknown>) {
  return Object.keys(a).length === Object.keys(b).length && Object.keys(a).every(key => sameSetting(a[key], b[key]));
}

function sameSetting(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) || Array.isArray(b)) {
    return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((item, i) => sameSetting(item, b[i]));
  }
  return !!a && !!b && typeof a === 'object' && typeof b === 'object' &&
    sameSettings(a as Record<string, unknown>, b as Record<string, unknown>);
}

function comparisonIssue(base: Report, current: Report) {
  if (!base.plan || !current.plan) return '历史报告缺少评测方案，无法对比。';
  if (base.datasetSha256 !== current.datasetSha256 || base.cases.length !== current.cases.length ||
      (base.plan.judge.kind !== 'python' && base.cases.some((item, i) => item.expected !== current.cases[i].expected))) return '测试数据或标注不同，无法逐行对比。';
  if (!sameSettings(base.plan.renderer, current.plan.renderer)) return '输入格式不同，无法对比。';
  // Tool property order can change the actual prompt rendered by the model template.
  if (base.plan.tools.mode !== current.plan.tools.mode ||
      JSON.stringify(base.plan.tools.definitions) !== JSON.stringify(current.plan.tools.definitions)) return '工具定义不同，无法对比。';
  if (replayEnabled(base.plan) && base.plan.judge.receiptPrefix !== current.plan.judge.receiptPrefix)
    return '模拟回执前缀不同，无法对比。';
  if (!sameSetting(base.historicalJudge, current.historicalJudge) ||
      !sameSettings(effectiveJudge(base.plan.judge), effectiveJudge(current.plan.judge)))
    return '判题规则不同，无法对比。';
  return '';
}

function scores(rows: Case[], kind: Comparison) {
  const compared = rows.filter(row => row.compared !== false);
  const sum = (key: 'hit' | 'expected') => compared.reduce((total, row) => total + row[key], 0);
  const hit = sum('hit');
  return [
    {title: '准确率', note: '整条匹配 / 全部输入', value: rows.filter(row => row.matched).length, total: rows.length},
    ...(kind === 'text' || !compared.length ? [] : [
      {title: '精确率', note: kind === 'python' ? '正确命中 / 实际比较值' : '正确命中 / 全部调用',
        value: hit, total: compared.reduce((total, row) => total + row.calls, 0)},
      {title: '召回率', note: kind !== 'calls' ? '正确命中 / 标注值' : '正确命中 / 应调用', value: hit, total: sum('expected')},
    ]),
  ];
}
const count = new Intl.NumberFormat('zh-CN');

function selectionNotes(row: Case) {
  const schemaErrors = row.invalid - row.rangeErrors - row.checkErrors;
  return [
    row.compared !== false && row.expected > row.hit && '未命中 ' + (row.expected - row.hit),
    row.extra > 0 && '多余结果 ' + row.extra,
    row.rangeErrors > 0 && '超出范围 ' + row.rangeErrors,
    row.checkErrors > 0 && '未通过自定义校验 ' + row.checkErrors,
    schemaErrors > 0 && '格式错误 ' + schemaErrors,
    row.duplicate > 0 && '重复结果 ' + row.duplicate,
    !row.completed && '未正常结束',
  ].filter(note => typeof note === 'string');
}

export default defineComponent({
  props: {
    snapshot: {type: Object as PropType<Snapshot>, required: true},
    disabled: {type: Boolean, required: true},
    onRefresh: {type: Function as PropType<() => Promise<void>>, required: true},
  },
  setup(props) {
    const filter=ref(0), page=ref(1), line=ref(''), loading=ref(false), failed=ref(false);
    const result=shallowRef<Result>();
    const baseline = shallowRef<Report>();
    const chosen = ref('');
    const chosenPlan = ref('');
    const latestReportId = ref('');
    const displayedReportId = computed(() => result.value?.status === 'completed' ? result.value.reportId : '');
    const pinnedReportId = computed(() => displayedReportId.value === latestReportId.value ? '' : displayedReportId.value);
    const catalog = shallowRef<EvaluationCatalog>();
    const reportOptions = computed(() => {
      const reports = new Map(catalog.value?.reports.map(item => [item.reportId, item]));
      const active = result.value;
      if (active?.status === 'completed' && !reports.has(active.reportId)) {
        reports.set(active.reportId, {reportId: active.reportId, name: active.plan?.name ?? '历史评测',
          model: active.model, rows: active.cases.length});
      }
      return Array.from(reports.values(), item => {
        const latest = item.reportId === latestReportId.value;
        const rows = `${count.format(item.rows)} 条`;
        const shortId = item.reportId.slice(0, 8);
        const label = [item.name, latest ? '最新' : '', item.model, rows, shortId].filter(Boolean).join(' ');
        return {value: item.reportId, label, name: item.name, latest, model: item.model, rows, shortId};
      });
    });
    const showReportPicker = computed(() => reportOptions.value.length > 1 ||
      (reportOptions.value.length > 0 && !displayedReportId.value));
    const catalogError = ref('');
    const confirmation = shallowRef<Confirmation>();
    const editor = shallowRef<Editor>();
    const planEditor = shallowRef<EvaluationPlan>();
    const opener = shallowRef<HTMLElement | null>(null);
    const pending = ref(false);
    const actionError = ref('');
    const evaluation = computed(() => props.snapshot.evaluation);
    const running = computed(() => evaluation.value?.status === 'running');
    const models = computed(() => props.snapshot.assets.filter(asset => asset.kind === 'model' && asset.format === 'gguf' && asset.available));
    const selected = computed(() => models.value.find(model => model.id === chosen.value));
    const selectedPlan = computed(() => catalog.value?.plans.find(plan => plan.id === chosenPlan.value));
    const selectedDataset = computed(() => catalog.value?.datasets.find(dataset => dataset.id === selectedPlan.value?.dataset));
    const stalePlan = computed(() => !!selectedPlan.value && (!selectedDataset.value ||
      selectedDataset.value.revision !== selectedPlan.value.datasetRevision || !selectedDataset.value.counts[selectedPlan.value.split]));
    const options = computed(() => models.value.map(model => ({value: model.id, label: model.name, path: model.path})));
    const startBlocked = computed(() => props.disabled || pending.value || props.snapshot.busy || running.value || stalePlan.value || !selectedPlan.value);
    const cancelBlocked = computed(() => props.disabled || pending.value || !running.value);
    let request: AbortController | undefined;
    let catalogRequest: AbortController | undefined;

    async function loadCatalog() {
      catalogRequest?.abort();
      const controller = new AbortController();
      catalogRequest = controller;
      const timeout = window.setTimeout(() => controller.abort(), 12000);
      try {
        const data = await evaluationGet<EvaluationCatalog>('/api/evaluation-plans', controller.signal);
        if (catalogRequest !== controller) return;
        if (![data.plans, data.datasets, data.reports].every(Array.isArray)) throw new ApiError('评测方案列表无效。');
        catalog.value = data;
        catalogError.value = '';
        if (!data.plans.some(plan => plan.id === chosenPlan.value)) chosenPlan.value = data.plans[0]?.id ?? '';
      } catch {
        if (catalogRequest === controller) catalogError.value = '无法读取评测方案。';
      } finally {
        window.clearTimeout(timeout);
        if (catalogRequest === controller) catalogRequest = undefined;
      }
    }

    async function load(reportId = pinnedReportId.value, keepSelection = false) {
      request?.abort();
      const controller = new AbortController();
      request = controller;
      const timeout = setTimeout(() => controller.abort(), 12000);
      loading.value = true;
      try {
        const query = reportId ? `?${new URLSearchParams({ report: reportId })}` : '';
        const report = await evaluationGet<Result>(`/api/selection-report${query}`, controller.signal);
        if (request === controller) {
          if (!reportId) latestReportId.value = report.status === 'completed' ? report.reportId : '';
          if (keepSelection) return;
          const previous = result.value;
          result.value = report;
          failed.value = false;
          if (previous?.status !== 'completed' || report.status !== 'completed' || previous.reportId !== report.reportId) {
            page.value = 1;
            line.value = '';
            filter.value = 0;
          }
        }
      } catch {
        if (request === controller) failed.value = true;
      } finally {
        clearTimeout(timeout);
        if (request === controller) {
          request = undefined;
          loading.value = false;
        }
      }
    }
    onMounted(() => { void loadCatalog(); void load(); });
    onBeforeUnmount(() => {
      const controller = request;
      request = undefined;
      controller?.abort();
      const catalogController = catalogRequest;
      catalogRequest = undefined;
      catalogController?.abort();
    });
    watch([() => evaluation.value?.status, () => evaluation.value?.revision], ([status]) => {
      if (status === 'completed') {
        void loadCatalog();
        void load('', !!pinnedReportId.value);
      }
    });
    watch(() => props.snapshot.datasets?.map(dataset => `${dataset.id}:${dataset.revision}:${dataset.archived}`).join(','), () => {
      void loadCatalog();
    });

    function openPlan(event: Event, initial: EvaluationPlan) {
      const target = event.currentTarget ?? document.activeElement;
      opener.value = target instanceof HTMLElement ? target : null;
      planEditor.value = initial;
    }

    async function savePlan(plan: EvaluationPlan): Promise<EvaluationPlan> {
      const updated: EvaluationPlan = await action(props.snapshot, 'evaluation/save', { plan, confirmed: true });
      if (catalog.value) {
        const plans = catalog.value.plans.filter(item => item.id !== updated.id);
        catalog.value = { ...catalog.value, plans: [updated, ...plans] };
      }
      chosenPlan.value = updated.id;
      void loadCatalog();
      return updated;
    }

    async function previewPlan(plan: EvaluationPlan, row: number, trial?: string): Promise<EvaluationPreview> {
      return action(props.snapshot, 'evaluation/preview', { plan, row, ...(trial === undefined ? {} : {trial}) });
    }

    function applyReview(reportId: string, row: number, review: Review) {
      const report = result.value;
      if (report?.status !== 'completed' || report.reportId !== reportId) return;
      result.value = { ...report, cases: report.cases.map((item, index) => index === row - 1 ? { ...item, passed: review.passed } : item) };
      void load();
    }

    function confirmStart() {
      const asset = selected.value;
      const plan = selectedPlan.value;
      const dataset = selectedDataset.value;
      if (startBlocked.value || !asset || !plan || !dataset) return;
      actionError.value = '';
      confirmation.value = {kind: 'start', asset, plan, datasetName: dataset.name, revision: props.snapshot.revision};
    }

    function confirmCancel() {
      if (cancelBlocked.value) return;
      actionError.value = '';
      confirmation.value = {kind: 'cancel', model: evaluation.value?.model, revision: props.snapshot.revision};
    }

    function closeConfirmation() {
      if (!pending.value) confirmation.value = undefined;
    }

    async function submitConfirmation() {
      const operation = confirmation.value;
      if (!operation || (operation.kind === 'start' ? startBlocked.value : cancelBlocked.value)) return;
      pending.value = true;
      actionError.value = '';
      const snapshot = {...props.snapshot, revision: operation.revision};
      try {
        if (operation.kind === 'start') {
          await action(snapshot, 'evaluation/start', {confirmed: true, asset: operation.asset.id,
            planId: operation.plan.id, planRevision: operation.plan.revision});
        } else {
          await action(snapshot, 'evaluation/cancel', {confirmed: true});
        }
        confirmation.value = undefined;
      } catch (cause) {
        actionError.value = cause instanceof ApiError ? cause.message : '评测操作失败，请重试。';
      } finally {
        try {
          await props.onRefresh();
        } finally {
          pending.value = false;
        }
      }
    }

    function createPlan(event: Event) {
      const datasets = catalog.value?.datasets;
      const dataset = datasets?.find(item => Object.values(item.counts).some(total => total > 0)) ?? datasets?.[0];
      openPlan(event, defaultPlan(dataset));
    }

    function plansView() {
      const data = catalog.value;
      const plan = selectedPlan.value;
      const dataset = selectedDataset.value;
      return <section class="panel stack">
        <div class="section-head">
          <h3>评测方案</h3>
          {plan && <FButton variant="secondary" disabled={props.disabled} onClick={event => openPlan(event, plan)}>编辑方案</FButton>}
        </div>
        {catalogError.value && <FAlert tone="danger" v-slots={{actions: () =>
          <FButton variant="secondary" onClick={loadCatalog}>重试</FButton>}}>{catalogError.value}</FAlert>}
        {data?.plans.length ? <CatalogSelect label="已保存的方案" srOnlyLabel name="evaluationPlan" modelValue={chosenPlan.value}
          options={data.plans.map(item => {
            const detail = `第 ${item.revision} 版`;
            return {value: item.id, label: `${item.name} ${detail}`, title: item.name, detail};
          })} v-slots={{option: optionFacts, value: optionFacts}}
          onUpdate:modelValue={value => { chosenPlan.value = value; }}/> : data && <p>还没有保存的方案。</p>}
        {plan && <p class="muted inline-facts"><span>{dataset?.name ?? '数据集不可用'}</span>
          <span>{dataset && !stalePlan.value &&
          Object.values(dataset.counts).filter(total => total > 0).length === 1 && dataset.counts[plan.split] > 0
          ? `${count.format(dataset.counts[plan.split])} 条` : splitNames[plan.split]}</span><span>{judgeNames[plan.judge.kind]}</span></p>}
        {stalePlan.value && <FAlert tone="warning">请编辑方案，检查数据集版本和划分，再开始评测。</FAlert>}
      </section>;
    }

    function operationsView() {
      const current = evaluation.value;
      const label = current?.status === 'running' ? '评测进行中' : current?.status === 'completed' ? '评测已完成' :
        current?.status === 'failed' ? '评测失败' : current?.status === 'cancelled' ? '评测已取消' : '';
      if (!label && !selectedPlan.value) return null;
      const previousReport = result.value?.status === 'completed' && current?.status !== 'completed' && !pinnedReportId.value;
      return <section class="panel stack">
        {current?.status === 'running' ?
          <div class="stack">
            <div class="section-head"><div role="status" class="inline-facts"><strong>{label}</strong>
              {current.model && <span translate="no">{current.model}</span>}</div>
              <FButton variant="ghost" class="danger-text" disabled={cancelBlocked.value} onClick={confirmCancel}>取消评测</FButton></div>
            <FProgress aria-label="评测进度" value={current.total && current.total > 0 ? current.processed : undefined} max={current.total || undefined}/>
            <p class="muted">{current.processed === undefined ? '等待评测进度…' :
              `已处理 ${count.format(current.processed)}${current.total ? ` / ${count.format(current.total)}` : ''} 条输入`}</p>
            {current.message && <p class="muted">{current.message}</p>}
          </div> :
          !selectedPlan.value ? null : models.value.length ?
            <div class="row evaluation-picker">
              <div class="grow"><CatalogSelect name="evaluationModel" label="评测模型" placeholder="选择已登记的 GGUF 模型…"
                options={options.value} modelValue={selected.value?.id ?? ''} disabled={props.disabled || pending.value || props.snapshot.busy}
                onUpdate:modelValue={value => { chosen.value = value; }}
                v-slots={{option: ({option}: {option: ModelOption}) =>
                  <div class="resource-option"><div>{option.label}</div><small class="resource-path" translate="no">{option.path}</small></div>}}/></div>
              <FButton variant="primary" disabled={startBlocked.value || !selected.value} onClick={confirmStart}>开始评测</FButton>
            </div> :
            <p>请先前往<a href="/?page=models">模型</a>，登记可用的 GGUF 文件。</p>}
        {!running.value && props.snapshot.busy && <p class="muted" role="status">等待当前任务结束后再开始评测。</p>}
        {label && current?.status !== 'running' && <FAlert aria-live="polite" tone={current?.status === 'failed' ? 'danger' : current?.status === 'completed' ? 'success' : 'warning'}>
          <div class="inline-facts"><strong>{label}</strong>{current?.model && <span translate="no">{current.model}</span>}</div>
          {current?.message && current.status !== 'cancelled' && <p>{current.message}</p>}
        </FAlert>}
        {previousReport && label && <p class="muted">下方是上次完成的评测报告。</p>}
      </section>;
    }

    function confirmationView(operation: Confirmation) {
      const start = operation.kind === 'start';
      const model = start ? operation.asset.name : operation.model;
      return <FDialog class="evaluation-dialog" modelValue title={start ? '开始评测？' : '取消当前评测？'} closeLabel="关闭"
        dismissible={!pending.value} onUpdate:modelValue={open => { if (!open) closeConfirmation(); }}
        v-slots={{actions: () => <>
          <FButton variant="secondary" disabled={pending.value} onClick={closeConfirmation}>{start ? '返回' : '继续评测'}</FButton>
          <FButton variant={start ? 'primary' : 'danger'} loading={pending.value}
            disabled={start ? startBlocked.value : cancelBlocked.value} onClick={submitConfirmation}>
            {pending.value ? '提交中…' : start ? '确认开始评测' : '确认取消评测'}
          </FButton>
        </>}}>
        <div class="stack evaluation-dialog-body">
          {model && <strong translate="no">{model}</strong>}
          {start ? <>
            <small class="resource-path" translate="no">{operation.asset.path}</small>
            <dl class="grid-2">
              <div><dt>评测方案</dt><dd class="inline-facts"><span>{operation.plan.name}</span>{' '}<span>第 {operation.plan.revision} 版</span></dd></div>
              <div><dt>数据范围</dt><dd class="inline-facts"><span>{operation.datasetName}</span>{' '}
                <span>第 {operation.plan.datasetRevision} 版</span>{' '}<span>{splitNames[operation.plan.split]}</span></dd></div>
            </dl>
            {operation.plan.saveDetails ? <FAlert tone="warning">{savedDetailsNote}</FAlert> : <p>{temporaryDetailsNote}</p>}
          </> :
            <p>取消后会保留上次完成的报告。</p>}
          {actionError.value && <FAlert tone="danger" aria-live="polite">{actionError.value}</FAlert>}
        </div>
      </FDialog>;
    }
    const summary = computed(() => {
      const report = result.value;
      if (report?.status !== 'completed') return null;
      const rows=report.cases;
      const plan = report.plan;
      const comparison: Comparison = plan ? rules[plan.judge.kind].comparison : 'archive';
      const base = baseline.value;
      const canCompare = !!base || (!!plan && showReportPicker.value);
      const passed = rows.filter(row => row.passed).length;
      const automatic = rows.filter(row => row.automaticPassed).length;
      const overridden = rows.filter(row => row.passed !== row.automaticPassed).length;
      const differentVerdict = overridden > 0 || rows.some(row => !row.automaticPassed && row.matched);
      const pinned = base?.reportId === report.reportId;
      const issue = base && !pinned ? comparisonIssue(base, report) : '';
      const rowFilters = comparison === 'text' ? filters.slice(0, 2)
        : [...filters];
      const metrics = scores(rows, comparison);
      const reference = base && !pinned && !issue ? scores(base.cases, comparison) : [];
      if (base && reference.length) {
        rowFilters.push(
          {name: '新增匹配', alwaysVisible: true, match: (row, i) => row.matched && !base.cases[i].matched},
          {name: '不再匹配', alwaysVisible: true, match: (row, i) => !row.matched && base.cases[i].matched},
        );
      }
      const counts = rowFilters.map(({match}) => rows.reduce((total, row, i) => total + Number(match(row, i)), 0));
      return {report, rows, plan, comparison, base, canCompare, passed, automatic, overridden, differentVerdict,
        pinned, issue, rowFilters, metrics, reference, counts};
    });

    const matchingRows = computed(() => {
      const data = summary.value;
      if (!data) return [];
      const active = data.rowFilters[filter.value] ?? data.rowFilters[0];
      const indices: number[] = [];
      data.rows.forEach((row, i) => { if (active.match(row, i)) indices.push(i); });
      return indices;
    });

    function reportView() {
      if (!summary.value) return null;
      const {report, rows, plan, comparison, base, canCompare, passed, automatic, overridden, differentVerdict,
        pinned, issue, rowFilters, metrics, reference, counts} = summary.value;
      const datasetName = catalog.value?.datasets.find(item => item.id === plan?.dataset)?.name;
      const policy = report.plan ? report.plan.judge : report.archiveRules;
      const parameters = report.historicalJudge ?? (policy && effectiveJudge(policy).parameters);
      const python = plan?.judge.kind === 'python' ? plan.judge : undefined;
      const activeFilter = rowFilters[filter.value] ?? rowFilters[0];
      const query = line.value.trim();
      const number = /^\d+$/.test(query) ? Number(query) : 0;
      const entries = query ? (number > 0 && number <= rows.length ? [number - 1] : []) : matchingRows.value;
      const pages = Math.max(1, Math.ceil(entries.length / pageSize));
      const currentPage = Math.min(page.value, pages);
      const valueLabel = comparison === 'text' ? '匹配 / 标注' : '命中 / 标注';
      return <>
        <section class="panel stack">
          <div class="section-head">
            <div><h3 translate="no">{report.model}</h3>
              {canCompare && <span class="muted inline-facts" translate="no"><span>模型 {report.modelSha256.slice(0,12)}</span>
                {base && !pinned && <span>基准 {base.modelSha256.slice(0,12)}（报告 {base.reportId.slice(0,8)}）</span>}</span>}
            </div>
            {canCompare && <FButton size="sm" variant="secondary" disabled={loading.value} onClick={() => {
              baseline.value = base ? undefined : report;
              filter.value = 0;
              line.value = '';
              page.value = 1;
            }}>{base ? '取消对比' : '设为基准'}</FButton>}
          </div>
          {differentVerdict && <p role="status" class="inline-facts"><span>按规则通过 {count.format(automatic)} / {count.format(rows.length)}</span>
            {overridden > 0 && <span>人工改判 {count.format(overridden)} 条，最终通过 {count.format(passed)} / {count.format(rows.length)}</span>}</p>}
          {pinned && <p role="status">已设为基准。请在上方切换到另一份报告。</p>}
          {issue && <FAlert tone="warning">{issue}</FAlert>}
          <div class="score-row">{metrics.map(({title,note,value,total}) => {
            const other = reference.find(metric => metric.title === title);
            return <div key={title}><h4>{title}</h4>
              <div class="row"><strong>{total?percent.format(value/total):'—'}</strong><span>{count.format(value)} / {count.format(total)}</span></div>
              {other && <p>基准 {other.total ? percent.format(other.value / other.total) : '—'}（{count.format(other.value)} / {count.format(other.total)}）</p>}
              <span class="muted">{note}</span></div>;
          })}</div>
          {typeof plan?.saveDetails === 'boolean' && <p class="muted">逐条详情{plan.saveDetails ? '以明文保存在本机。' : '仅在内存中暂存。'}</p>}
          <TrainerDisclosure v-slots={{summary: () => <span class="inline-facts">
            <span>{plan && !showReportPicker.value ? plan.name : '本次评测设置'}</span>{' '}
            {plan && <span class="muted fact-count">第 {plan.revision} 版</span>}
          </span>}}>
            <dl class="grid-2">
              {!canCompare && <div><dt>模型摘要</dt><dd><code translate="no">{report.modelSha256.slice(0,12)}</code></dd></div>}
              <div><dt>数据集</dt><dd>{datasetName ?? plan?.dataset} <code translate="no">{report.datasetSha256.slice(0,12)}</code></dd></div>
              {plan && <>
                <div><dt>数据划分</dt><dd class="inline-facts"><span>{splitNames[plan.split]}</span>
                  <span>数据集第 {plan.datasetRevision} 版</span></dd></div>
                <div><dt>输入格式</dt><dd>{plan.renderer.numberLines ? '添加行号' : '原文'}</dd></div>
                <div><dt>工具来源</dt><dd>{toolNames[plan.tools.mode]}</dd></div>
                {replayEnabled(plan) && <div><dt>模拟回执前缀</dt><dd><code translate="no">{plan.judge.receiptPrefix || '无前缀'}</code></dd></div>}
              </>}
              <div><dt>判题方式</dt><dd>{plan && !report.historicalJudge ? judgeNames[plan.judge.kind] : '历史记录'}</dd></div>
              {python && <div><dt>执行环境</dt><dd><code class="inline-facts" translate="no"><span>API v{python.apiVersion}</span><span>{python.runtime}</span></code></dd></div>}
            </dl>
            <div class="stack evaluation-plan-details">
              {python ? <TrainerDisclosure summary="Python 判题脚本">{evaluationCode(python.source, 'Python 判题脚本')}</TrainerDisclosure>
                : parameters && <TrainerDisclosure summary="判题参数">{evaluationCode(JSON.stringify(parameters, null, 2), '判题参数')}</TrainerDisclosure>}
              {!plan && <p class="muted">归档报告缺少原始评测方案，可查看已保存的结果。</p>}
              {plan && <>
                <TrainerDisclosure summary="用户消息模板">{evaluationCode(plan.renderer.template, '用户消息模板')}</TrainerDisclosure>
                {plan.renderer.system && <TrainerDisclosure summary="系统消息">{evaluationCode(plan.renderer.system, '系统消息')}</TrainerDisclosure>}
                {Object.keys(plan.renderer.rules).length > 0 && <TrainerDisclosure summary="渲染规则">{evaluationCode(JSON.stringify(plan.renderer.rules, null, 2), '渲染规则')}</TrainerDisclosure>}
                {plan.tools.mode === 'custom' && <TrainerDisclosure summary="自定义工具">{evaluationCode(JSON.stringify(plan.tools.definitions, null, 2), '自定义工具')}</TrainerDisclosure>}
              </>}
            </div>
          </TrainerDisclosure>
        </section>
        <section class="panel stack">
          <div class="section-head"><h3 id="evaluation-rows" tabindex={-1}>逐行复核</h3>
            <FInput aria-label="按行号查找" name="evaluationRow" type="search" inputmode="numeric" placeholder="按行号查找…" modelValue={line.value} onUpdate:modelValue={v=>{line.value=v;page.value=1;}}/>
          </div>
          <div class="row">{rowFilters.map(({name, alwaysVisible}, index) => {
            const matches = counts[index];
            if (!alwaysVisible && !matches && activeFilter !== rowFilters[index]) return null;
            const active = !query && activeFilter === rowFilters[index];
            return <FButton key={name} size="sm" aria-pressed={active} variant={active ? 'primary' : 'secondary'}
              onClick={() => { filter.value = index; line.value = ''; page.value = 1; }}><span>{name}</span>{' '}<span class="fact-count">{count.format(matches)}</span></FButton>;
          })}</div>
          <RecordPager label="评测明细" page={currentPage} size={pageSize} total={entries.length} onPage={value => {page.value=value;}}/>
          {entries.length===0?<p role="status">{query?'请输入 1 至 '+rows.length+' 的行号。':'没有符合条件的样本。'}</p>:
            <div class="table-scroll" tabindex={0} role="region" aria-label="评测明细表格"><table class="evaluation-table" role="table" aria-label="评测明细">
              <thead role="rowgroup"><tr role="row"><th role="columnheader" scope="col">行号</th><th role="columnheader" scope="col">{valueLabel}</th>
                <th role="columnheader" scope="col">判定</th><th role="columnheader" scope="col">操作</th></tr></thead>
              <tbody role="rowgroup">{entries.slice((currentPage-1)*pageSize,currentPage*pageSize).map(index=>{
                const row = {...rows[index], number: index + 1};
                const notes = comparison === 'text'
                  ? [row.invalid && '输出格式无效', !row.completed && '未正常结束'].filter(note => typeof note === 'string')
                  : selectionNotes(row);
                return <tr role="row" key={row.number}>
                  <th role="rowheader" scope="row">#{row.number}</th>
                  <td role="cell"><span aria-hidden="true" class="evaluation-value-label">{valueLabel} </span>
                    {row.compared === false ? '—' : `${row.hit} / ${row.expected}`}{comparison === 'python'
                    ? row.compared && <div class="muted">{row.calls} 个比较值</div>
                    : comparison !== 'text' && <div class="muted">{row.calls} 次调用</div>}</td>
                  <td role="cell"><FTag color={row.passed ? 'success' : 'danger'}>{row.passed ? '通过' : '未通过'}</FTag>
                    {notes.length > 0 && <div class="muted inline-facts">{notes.map(note => <span key={note}>{note}</span>)}</div>}
                    {row.matched && !row.automaticPassed && <div>匹配但未满足通过条件</div>}
                    {row.passed !== row.automaticPassed && <div>人工改判</div>}</td>
                  <td role="cell"><FButton size="sm" variant="secondary" aria-label={`复核第 ${row.number} 行`}
                    onClick={event => {
                      opener.value = event.currentTarget instanceof HTMLElement ? event.currentTarget : null;
                      editor.value = {kind: 'row', reportId: report.reportId, row: row.number, counts: row, notes: notes.join('，'), comparison};
                    }}>复核</FButton></td>
                </tr>;
              })}</tbody>
            </table></div>}
        </section>
      </>;
    }
    return ()=><>
      <div class="section-head page-head">
        <h2>模型评测</h2>
        <FButton disabled={props.disabled || !catalog.value} onClick={createPlan}>新建方案</FButton>
      </div>
      {plansView()}
      {operationsView()}
      <div class="section-head">
        <h3>评测报告</h3>
        <FButton variant="secondary" size="sm" disabled={loading.value} onClick={() => { void loadCatalog(); void load(); }}>刷新报告</FButton>
      </div>
      {showReportPicker.value &&
        <CatalogSelect label="查看报告" srOnlyLabel name="evaluationReport" modelValue={displayedReportId.value}
          disabled={loading.value} options={reportOptions.value}
          v-slots={{value: ({option}: {option: ReportOption}) => reportLabel(option, true),
            option: ({option}: {option: ReportOption}) => reportLabel(option, false)}}
          onUpdate:modelValue={value => { void load(value === latestReportId.value ? '' : value); }}/>}
      {loading.value && <FSpinner aria-label="加载评测"/>}
      {failed.value && <FAlert tone="danger" aria-live="polite">{result.value?'刷新失败，仍显示上次的报告。':'无法读取评测报告，请重试。'}</FAlert>}
      {result.value?.status==='completed' && reportView()}
      {result.value?.status==='missing' && <FAlert>还没有评测报告。</FAlert>}
      {result.value?.status==='invalid' && <FAlert tone="warning">报告格式有误，请重新运行评测。</FAlert>}
      {result.value?.status==='offline' && <FAlert tone="warning">暂时无法读取报告。服务恢复后可刷新。</FAlert>}
      {confirmation.value && confirmationView(confirmation.value)}
      {editor.value && <EvaluationReview editor={editor.value} opener={opener.value} snapshot={props.snapshot} disabled={props.disabled}
        onClose={() => { editor.value = undefined; }} onReviewSaved={applyReview}/>}
      {planEditor.value && <EvaluationPlanEditor initial={planEditor.value} datasets={catalog.value?.datasets ?? []} disabled={props.disabled}
        opener={opener.value} onClose={() => { planEditor.value = undefined; }} onSave={savePlan} onPreview={previewPlan}/>}
    </>;
  }
});
