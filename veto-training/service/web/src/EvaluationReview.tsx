import { callError, callOutcome, completionRule, type Comparison, type Unmet } from './evaluationRules';
import TrainerDisclosure from './TrainerDisclosure';
import { messageBody, originalTargets, referenceBody, referenceTitle, sameOutputMessage, sameTextTarget } from './EvaluationMessages';
import { evaluationCode } from './EvaluationCode';
import { FAlert, FButton, FDialog, FInput, FSegmented, FSelect, FSpinner, FTag } from '@focess/ui';
import { computed, defineComponent, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch, type PropType } from 'vue';
import { action, ApiError, type Snapshot } from './api';
import { evaluationGet, type NativeMessage, type ReferenceOutput, type ComparisonItem } from './evaluationApi';

type Disposition = 'auto' | 'pass' | 'fail';
export type Review = { revision: number; disposition: Disposition; note: string; passed: boolean; automaticPassed: boolean };
type Call = ComparisonItem & {name: string | null; arguments: string | null};
type Turn = {
  finishReason: string | null; content: string | null; calls: Call[];
  additions?: NativeMessage[]; response?: NativeMessage | null;
};
type RowDetail = ReferenceOutput & {
  reportId: string; row: number; source: string | null; expectedValues: string[] | null;
  retention: 'saved' | 'temporary' | 'expired' | 'archive';
  messages: NativeMessage[] | null; tools: unknown[] | null; reconstructed?: boolean;
  requestOptions?: Record<string, unknown> | null;
  actual: { status: 'recorded' | 'not-recorded' | 'no-calls' | 'expired'; turns: Turn[]; truncated?: boolean; reason?: string; items?: ComparisonItem[] };
  review: Review;
};
type Draft = Pick<Review, 'disposition' | 'note'>;
export type Editor = {
  kind: 'row'; reportId: string; row: number; notes: string; comparison: Comparison;
  counts: {compared?: boolean; hit: number; expected: number; completed: boolean; unmet: Unmet[]};
};

const choices: { value: Disposition; label: string }[] = [
  { value: 'auto', label: '按规则判定' }, { value: 'pass', label: '标为通过' }, { value: 'fail', label: '标为未通过' },
];
const retentionNotes = {
  saved: '',
  temporary: '逐条详情暂存在内存中。下一次评测成功完成或服务重启后将无法查看。',
  expired: '逐条详情已过期。此报告仍保留得分、方案和复核记录。',
  archive: '',
};

const RawEvidence = defineComponent({
  props: {
    title: {type: String, required: true},
    value: {type: Function as PropType<() => unknown>, required: true},
  },
  setup(props) {
    const open = ref(false);
    const toggle = {onToggle: (event: Event) => {
      if (event.currentTarget instanceof HTMLDetailsElement) open.value = event.currentTarget.open;
    }};
    return () => {
      const label = props.title;
      return <TrainerDisclosure {...toggle} summary={props.title} summaryAttrs={{'aria-label': label}}>
        {open.value && evaluationCode(JSON.stringify(props.value(), null, 2), label)}
      </TrainerDisclosure>;
    };
  },
});

const ReviewInput = defineComponent({
  props: {
    detail: {type: Object as PropType<RowDetail>, required: true},
  },
  setup(props) {
    const view = ref('messages');
    const index = ref(0);
    return () => {
      const {messages, source, reconstructed, tools, actual} = props.detail;
      const request = turnRequest(props.detail, index.value);
      const history = request?.messages ?? messages;
      const options = [
        {value: 'messages', label: reconstructed ? '重建的消息' : '请求消息'},
        ...(request ? [{value: 'request', label: '完整请求'}] : []),
        ...(source != null ? [{value: 'source', label: '样本原文'}] : []),
      ];
      const sample = view.value === 'source' || !history?.length;
      return <section class="stack evaluation-input" aria-label="模型输入">
        {history?.length && options.length > 1 ?
          <FSegmented label="输入视图" modelValue={view.value} options={options}
            onUpdate:modelValue={value => { view.value = String(value); }}/> :
          <h3>{sample ? '样本原文' : options[0].label}</h3>}
        {!history?.length && <p class="muted">报告未保存发送给模型的消息。</p>}
        {!sample && request && actual.turns.length > 1 && <div class="row">
          <FButton size="sm" disabled={!index.value} onClick={() => { index.value--; }}>上一轮</FButton>
          <span aria-live="polite">第 {index.value + 1} / {actual.turns.length} 轮</span>
          <FButton size="sm" disabled={index.value + 1 >= actual.turns.length} onClick={() => { index.value++; }}>下一轮</FButton>
        </div>}
        {sample ? source == null ? <p class="muted">报告未保存样本原文。</p> :
          evaluationCode(source, '测试输入原文', true) : view.value === 'request' && request ?
          evaluationCode(JSON.stringify(request, null, 2), `第 ${index.value + 1} 轮请求原文`) : <>
            {history?.map((message, n) => messageBody(message, `请求消息 ${n + 1}`))}
            {tools == null ? <p class="muted">报告未保存工具定义。</p> :
              tools.length > 0 && <RawEvidence title="工具定义" value={() => tools}/>}
          </>}
      </section>;
    };
  },
});

function turnRequest(detail: RowDetail, index: number) {
  const {messages, tools, reconstructed, requestOptions} = detail;
  const turns = detail.actual.turns.slice(0, index + 1);
  if (messages == null || tools == null || !requestOptions || reconstructed || !turns.length || turns.some(turn => !Array.isArray(turn.additions))) return undefined;
  return {
    ...requestOptions,
    messages: [...messages, ...turns.flatMap(turn => turn.additions ?? [])],
    ...(tools.length ? {tools} : {}),
  };
}

function expired(detail: RowDetail): RowDetail {
  return {reportId: detail.reportId, row: detail.row, review: detail.review,
    retention: 'expired', source: null, targetMessages: null, expectedValues: null, messages: null, tools: null, actual: {status: 'expired', turns: []}};
}

function outputValue(value: string) {
  return value === '' ? <span class="muted">空字符串</span> : <pre translate="no">{value}</pre>;
}

function outputComparison(detail: RowDetail) {
  const {actual, targetMessages: reference, referenceCalls, referenceError} = detail;
  const complete = actual.status === 'recorded' && !actual.truncated;
  const same = complete && !referenceCalls && !referenceError && reference?.length &&
    reference.length === actual.turns.length && reference.every((message, index) => sameOutputMessage(message, actual.turns[index].response));
  return <section class="evaluation-evidence" aria-label="输出对比">
    <div class={same ? 'evaluation-single' : 'evaluation-pair'}>
      <div>
        <h3>{same ? '参考输出与模型输出一致' : referenceTitle(detail)}</h3>
        {referenceBody(detail)}
      </div>
      {!same && <div>
        <h3>模型输出</h3>
        {actual.turns.map((turn, index) => <div key={index} class="evaluation-turn">
          {turn.response != null ? messageBody(turn.response, `模型消息 ${index + 1}`, index + 1) : <>
            <p class="muted">未保存完整响应</p>
            {turn.content !== null && outputValue(turn.content)}
            {turn.calls.map((call, n) => <div key={n}>
              <strong translate="no">{call.name ?? '未知工具'}</strong>
              {call.arguments !== null && evaluationCode(call.arguments, `第 ${index + 1} 轮调用 ${n + 1} 的参数`)}
            </div>)}
          </>}
        </div>)}
        {actual.status === 'not-recorded' && !actual.truncated && <p class="muted">报告未保存这条输入的模型输出。重新评测可生成新报告。</p>}
        {actual.status === 'no-calls' && <p class="muted">报告记录了 0 次工具调用，未保存模型回复。</p>}
      </div>}
    </div>
    {actual.truncated && <FAlert tone="warning">输出记录不完整。</FAlert>}
  </section>;
}

function judgeDetails(detail: RowDetail, comparison: Comparison, compared: boolean) {
  const {actual} = detail;
  const expectedValues = comparison === 'text' && sameTextTarget(detail) ? null : detail.expectedValues;
  const showMatches = comparison !== 'text' && compared;
  const hits = new Map<number, ComparisonItem>();
  const other: (ComparisonItem | Call)[] = [];
  const calls = actual.turns.flatMap(turn => turn.calls);
  const items = actual.items ?? calls;
  for (const item of items) {
    const target = item.targetIndex;
    if (showMatches && item.outcome === 'hit' && target !== undefined && Number.isInteger(target) &&
        target >= 0 && target < (expectedValues?.length ?? 0) && !hits.has(target)) {
      hits.set(target, item);
    } else other.push(item);
  }
  const complete = actual.status === 'recorded' && !actual.truncated;
  const canShowMisses = complete && other.every(call => call.outcome !== 'hit');
  return <TrainerDisclosure summary="判题详情">
    <div class="evaluation-judge">
      {actual.items && calls.map((call, index) => call.error &&
        <p key={index} class="inline-facts"><span>调用 {index + 1}</span><span>{callError(call.error)}</span></p>)}
      {expectedValues != null && (compared || expectedValues.length > 0) &&
        <h4 class="inline-facts"><span>判题标注</span><span class="muted fact-count">{expectedValues.length.toLocaleString('zh-CN')} 项</span></h4>}
      {expectedValues?.map((value, index) => {
        const hit = hits.get(index);
        return <div class="evaluation-result" key={index}>
          {showMatches && <div class="evaluation-outcome">
            {hit ? <FTag color="success">{callOutcome('hit')}</FTag> : canShowMisses && <FTag color="danger">未命中</FTag>}
          </div>}
          {outputValue(value)}
          {hit?.value != null && hit.value !== value && <div><strong>比较值</strong>{outputValue(hit.value)}</div>}
        </div>;
      })}
      {other.length > 0 && <h4>{actual.items ? '比较结果' : showMatches ? '其他调用' : '调用记录'}</h4>}
      {other.map((call, index) => <div class="evaluation-result" key={index}>
        {call.outcome && <FTag color={call.outcome === 'hit' ? 'success' : 'danger'}>{callOutcome(call.outcome)}</FTag>}
        {call.error && <p>{callError(call.error)}</p>}
        {outputValue(call.value ?? ('name' in call ? call.name ?? '未知工具' : '无比较值'))}
      </div>)}
      {actual.turns.some(turn => turn.finishReason != null) && <div class="evaluation-finish muted">
        {actual.turns.map((turn, index) => turn.finishReason != null &&
          <small key={index}>{actual.turns.length > 1 && `第 ${index + 1} 轮`}结束原因 <code translate="no">{turn.finishReason}</code></small>)}
      </div>}
    </div>
  </TrainerDisclosure>;
}

function rowEvidence(detail: RowDetail, editor: Editor) {
  const { actual, review, retention } = detail;
  const { counts, notes, comparison } = editor;
  const summaryOnly = actual.status !== 'recorded' || actual.truncated;
  const warning = summaryOnly || comparison === 'text' ? notes : !counts.completed ? '未正常结束' : '';
  return <>
    {summaryOnly && counts.compared !== false && <strong>{comparison === 'text' ? '匹配' : '命中'} {counts.hit} / {counts.expected}</strong>}
    {warning && <p>{warning}</p>}
    {counts.unmet.includes('historical') && <p>未满足此报告保存的历史判题要求。</p>}
    {counts.unmet.includes('completion') && <p>{completionRule}</p>}
    {review.disposition !== 'auto' && <p>按规则判定为{review.automaticPassed ? '通过' : '未通过'}。</p>}
    {retentionNotes[retention] && <p class="muted">{retentionNotes[retention]}</p>}
    {actual.status !== 'expired' && <>
      {actual.reason && evaluationCode(actual.reason, '判题说明')}
      {outputComparison(detail)}
      <ReviewInput detail={detail}/>
      {originalTargets(detail)}
      {judgeDetails(detail, comparison, counts.compared !== false)}
    </>}
  </>;
}

export default defineComponent({
  props: {
    editor: { type: Object as PropType<Editor>, required: true },
    opener: { type: Object as PropType<HTMLElement | null>, default: null },
    snapshot: { type: Object as PropType<Snapshot>, required: true },
    disabled: { type: Boolean, required: true },
    onClose: { type: Function as PropType<() => void>, required: true },
    onReviewSaved: { type: Function as PropType<(reportId: string, row: number, review: Review) => Promise<void>>, required: true },
  },
  setup(props) {
    const opener = props.opener;
    const loaded = shallowRef<RowDetail>();
    const saved = shallowRef<Draft>();
    const draft = shallowRef<Draft>();
    const loading = ref(false), pending = ref(false), discard = ref(false);
    const error = ref(''), feedback = ref('');
    const dirty = computed(() => JSON.stringify(draft.value) !== JSON.stringify(saved.value));
    const saveBlocked = computed(() => props.disabled || pending.value || !dirty.value);
    let request: AbortController | undefined;
    let temporaryGeneration = 0;

    watch([() => props.snapshot.csrf, () => props.snapshot.evaluation?.status, () => props.snapshot.evaluation?.revision],
      ([csrf, status, revision], [previousCsrf, previousStatus, previousRevision]) => {
        if (csrf === previousCsrf && !(status === 'completed' && (status !== previousStatus || revision !== previousRevision))) return;
        temporaryGeneration += 1;
        const detail = loaded.value;
        if (detail?.retention === 'temporary') loaded.value = expired(detail);
      });

    async function load() {
      if (loading.value) return;
      const editor = props.editor;
      const readGeneration = temporaryGeneration;
      const controller = new AbortController();
      request = controller;
      const timeout = window.setTimeout(() => controller.abort(), 12_000);
      loading.value = true;
      error.value = '';
      try {
        const endpoint = `/api/selection-case?${new URLSearchParams({ report: editor.reportId, row: String(editor.row) })}`;
        const body = await evaluationGet<RowDetail>(endpoint, controller.signal);
        if (request !== controller) return;
        if (body.reportId !== editor.reportId || body.row !== editor.row) {
          throw new ApiError('报告已更新。请刷新报告后重新打开这条记录。');
        }
        const { disposition, note } = body.review;
        loaded.value = body.retention === 'temporary' && readGeneration !== temporaryGeneration ? expired(body) : body;
        draft.value = { disposition, note };
        saved.value = draft.value;
      } catch (cause) {
        if (request === controller) error.value = cause instanceof ApiError ? cause.message : '读取失败，请重试。';
      } finally {
        window.clearTimeout(timeout);
        if (request === controller) {
          request = undefined;
          loading.value = false;
        }
      }
    }

    function warn(event: BeforeUnloadEvent) {
      if (dirty.value) {
        event.preventDefault();
        event.returnValue = '';
      }
    }

    onMounted(() => {
      window.addEventListener('beforeunload', warn);
      void load();
    });
    onBeforeUnmount(() => {
      window.removeEventListener('beforeunload', warn);
      const controller = request;
      request = undefined;
      controller?.abort();
      void nextTick(() => {
        if (opener?.isConnected && !opener.matches(':disabled')) opener.focus();
        else document.getElementById('evaluation-rows')?.focus();
      });
    });

    function close() {
      if (pending.value) return;
      if (dirty.value) discard.value = true;
      else props.onClose();
    }

    const cancelEvent = { onCancel: (event: Event) => { event.preventDefault(); close(); } };

    async function save() {
      const data = loaded.value;
      const changes = draft.value;
      if (!data || !changes || saveBlocked.value) return;
      pending.value = true;
      error.value = '';
      feedback.value = '';
      try {
        const { reportId, row } = data;
        const updated: Review = await action({ ...props.snapshot, revision: data.review.revision }, 'evaluation/review',
          { confirmed: true, reportId, row, ...changes });
        const current = loaded.value;
        if (current) loaded.value = { ...current, review: updated };
        draft.value = { disposition: updated.disposition, note: updated.note };
        await props.onReviewSaved(reportId, row, updated);
        saved.value = draft.value;
        feedback.value = '已保存复核结果。';
      } catch (cause) {
        error.value = cause instanceof ApiError ? cause.message : '保存失败，请重试。';
      } finally {
        pending.value = false;
      }
    }

    return () => {
      const changes = draft.value;
      const data = loaded.value;
      const locked = props.disabled || pending.value;
      return <>
        <FDialog {...cancelEvent} class="evaluation-dialog evaluation-detail" modelValue
          title={`复核第 ${props.editor.row} 行`}
          closeLabel="关闭对话框" dismissible={!pending.value} onUpdate:modelValue={open => { if (!open) close(); }}
          v-slots={{ actions: () => <>
            {data && <span class="evaluation-verdict" aria-label="当前判定">
              <FTag color={data.review.passed ? 'success' : 'danger'}>{data.review.passed ? '通过' : '未通过'}</FTag>
            </span>}
            <FButton variant="secondary" disabled={pending.value} onClick={close}>关闭</FButton>
            {!data && !loading.value && <FButton onClick={load}>重试</FButton>}
            {data && <FButton loading={pending.value} disabled={saveBlocked.value} onClick={save}>保存复核</FButton>}
          </> }}>
          <div class="stack evaluation-dialog-body">
            {loading.value && <p role="status" class="row"><FSpinner />读取中…</p>}
            {data && rowEvidence(data, props.editor)}
            {changes && <div class="stack">
              {changes.disposition !== 'auto' && <p class="muted">改判仅影响本行，保留原始标注和模型得分。</p>}
              <FSelect label="判定方式" name="reviewDisposition" options={choices} modelValue={changes.disposition} disabled={locked}
                onUpdate:modelValue={value => {
                  const choice = choices.find(item => item.value === value);
                  if (choice) { draft.value = { ...changes, disposition: choice.value }; feedback.value = ''; }
                }}/>
            </div>}
            {changes && <FInput label="备注（可选）" name="evaluationNote" type="textarea" autoGrow minRows={2} maxRows={6} maxlength={500} autocomplete="off"
              modelValue={changes.note} disabled={locked}
              onUpdate:modelValue={note => { draft.value = { ...changes, note }; feedback.value = ''; }}/>}
            {error.value && <FAlert tone="danger" aria-live="polite">{error.value}</FAlert>}
            {feedback.value && <p role="status">{feedback.value}</p>}
          </div>
        </FDialog>
        {discard.value && <FDialog modelValue title="放弃未保存的修改？" closeLabel="关闭确认"
          onUpdate:modelValue={open => { discard.value = open; }}
          v-slots={{ actions: () => <>
            <FButton variant="secondary" onClick={() => { discard.value = false; }}>继续编辑</FButton>
            <FButton variant="danger" onClick={props.onClose}>放弃修改</FButton>
          </> }} />}
      </>;
    };
  },
});
