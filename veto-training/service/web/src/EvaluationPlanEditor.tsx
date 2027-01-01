import { usePage } from './browse';
import CatalogSelect from './CatalogSelect';
import { callError, callOutcome, completionRule, replayEnabled, rules, toggles } from './evaluationRules';
import TrainerDisclosure from './TrainerDisclosure';
import { messageBody, originalTargets, referenceBody, referenceTitle, sameTextTarget } from './EvaluationMessages';
import { evaluationCode } from './EvaluationCode';
import { FAlert, FButton, FCheckbox, FDialog, FInput, FSelect } from '@focess/ui';
import { computed, defineComponent, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, type PropType } from 'vue';
import { ApiError } from './api';
import { optionFacts } from './optionFacts';
import { defaultPlan, judgeNames, savedDetailsNote, splitNames, temporaryDetailsNote, toolNames, type EvaluationDataset, type EvaluationPlan,
  type EvaluationPreview, type BuiltinJudge, type PythonJudge, type JudgeKind, type Split, type ToolMode } from './evaluationApi';

const splitOptions = (Object.keys(splitNames) as Split[]).map(value => ({ value, label: splitNames[value] }));
const judgeOptions = (Object.keys(judgeNames) as JudgeKind[]).map(value => ({ value, label: judgeNames[value] }));
const toolOptions = (Object.keys(toolNames) as ToolMode[]).map(value => ({ value, label: toolNames[value] }));
const inputOptions = [{ value: 'plain', label: '原文' }, { value: 'numbered', label: '添加行号' }];
const number = new Intl.NumberFormat('zh-CN');
const jsonObject = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const rendererExample = JSON.stringify({systemVariables: {tone: {default: '中性', lines: {'Use a formal tone.': '正式'}}}}, null, 2);

const maxPythonBytes = 64_000;
const pythonExample = `from veto_judge import Case, Result

def judge(case: Case):
    if not isinstance(case.expected.content, str):
        raise ValueError("Expected a text label")
    if not isinstance(case.actual.content, str):
        return Result.fail("没有收到文本回复")
    return Result.compare([case.expected.content], [case.actual.content])
`;
const trialExample = JSON.stringify([{message: {role: 'assistant', content: '示例回复', tool_calls: []}, finish_reason: 'stop'}], null, 2);

export default defineComponent({
  props: {
    initial: { type: Object as PropType<EvaluationPlan>, required: true },
    initialDataset: Object as PropType<EvaluationDataset>,
    revision: {type: Number, required: true},
    disabled: { type: Boolean, required: true },
    opener: { type: Object as PropType<HTMLElement | null>, default: null },
    onClose: { type: Function as PropType<() => void>, required: true },
    onSave: { type: Function as PropType<(plan: EvaluationPlan) => Promise<EvaluationPlan>>, required: true },
    onPreview: { type: Function as PropType<(plan: EvaluationPlan, row: number, trial?: string) => Promise<EvaluationPreview>>, required: true },
  },
  setup(props) {
    const draft = shallowRef(props.initial);
    let pythonSource = props.initial.judge.kind === 'python' ? props.initial.judge.source : pythonExample;
    let builtin: BuiltinJudge = props.initial.judge.kind === 'python' ? defaultPlan().judge : props.initial.judge;
    const toolJson = ref(JSON.stringify(props.initial.tools.definitions, null, 2));
    const rulesJson = ref(JSON.stringify(props.initial.renderer.rules ?? {}, null, 2));
    const invalidRules = ref('');
    const rendererExpanded = ref(false);
    const trialJson = ref('');
    const invalidTrial = ref('');
    const invalidSource = ref('');
    const importing = ref(false);
    const pythonFile = ref<HTMLInputElement>();
    const formState = () => JSON.stringify([draft.value, toolJson.value, rulesJson.value]);
    const baseline = ref(formState());
    const dirty = computed(() => formState() !== baseline.value);
    const datasets = usePage<EvaluationDataset & {duplicateName?: boolean}>('评测数据集', () => ({
      kind: 'evaluationDatasets', selected: draft.value.dataset,
    }), undefined, computed(() => props.revision));
    function findDataset(id: string) {
      const data = datasets.data.value;
      if (data?.selected?.id === id) return data.selected;
      return data?.items.find(item => item.id === id) ?? (!data && props.initialDataset?.id === id ? props.initialDataset : undefined);
    }
    const dataset = computed(() => findDataset(draft.value.dataset));
    const stale = computed(() => dataset.value && dataset.value.revision !== draft.value.datasetRevision);
    const rows = computed(() => dataset.value?.counts[draft.value.split] ?? 0);
    const request = ref<'save' | 'preview' | 'trial'>();
    const locked = computed(() => props.disabled || !!request.value || importing.value);
    const blocked = computed(() => locked.value || !rows.value || !!stale.value);
    const row = ref('1');
    const preview = shallowRef<EvaluationPreview>();
    const discard = ref(false);
    const error = ref(''), invalidName = ref(''), invalidTools = ref(''), invalidRow = ref(''), feedback = ref('');

    function warn(event: BeforeUnloadEvent) {
      if (dirty.value) {
        event.preventDefault();
        event.returnValue = '';
      }
    }

    onMounted(() => window.addEventListener('beforeunload', warn));
    onBeforeUnmount(() => {
      window.removeEventListener('beforeunload', warn);
      void nextTick(() => { if (props.opener?.isConnected) props.opener.focus(); });
    });

    function clearFeedback() {
      preview.value = undefined;
      error.value = '';
      feedback.value = '';
    }

    function change(values: Partial<EvaluationPlan>) {
      draft.value = { ...draft.value, ...values };
      clearFeedback();
    }

    function chooseDataset(id: string) {
      const selected = findDataset(id);
      if (!selected) return;
      const split = selected.counts[draft.value.split] ? draft.value.split : defaultPlan(selected).split;
      change({dataset: selected.id, datasetRevision: selected.revision, split});
      row.value = '1';
    }

    function updateRenderer(values: Partial<EvaluationPlan['renderer']>) {
      change({ renderer: { ...draft.value.renderer, ...values } });
    }

    function updateSource(source: string) {
      const judge = draft.value.judge;
      if (judge.kind !== 'python') return;
      invalidSource.value = '';
      change({judge: {...judge, source}});
    }

    async function importPython(event: Event) {
      const input = event.currentTarget as HTMLInputElement;
      const file = input.files?.[0];
      input.value = '';
      if (!file || locked.value) return;
      invalidSource.value = '';
      if (!/\.py$/i.test(file.name) || file.size > maxPythonBytes) {
        invalidSource.value = '请选择不超过 64,000 字节的 .py 文件。';
        return;
      }
      importing.value = true;
      try {
        const source = new TextDecoder('utf-8', {fatal: true}).decode(await file.arrayBuffer());
        updateSource(source);
        feedback.value = '脚本已导入。';
      } catch {
        invalidSource.value = '无法读取脚本，请选择 UTF-8 编码的 .py 文件。';
      } finally {
        importing.value = false;
        void nextTick(() => document.getElementById('evaluation-python-source')?.focus());
      }
    }

    function close() {
      if (request.value || importing.value) return;
      if (dirty.value) discard.value = true;
      else props.onClose();
    }

    const cancelEvent = {onCancel: (event: Event) => { event.preventDefault(); close(); }};

    function planFromForm(): EvaluationPlan | undefined {
      let plan = draft.value;
      if (plan.judge.kind === 'python') {
        const source = plan.judge.source;
        if (!source.trim() || new TextEncoder().encode(source).length > maxPythonBytes) {
          invalidSource.value = '请输入 Python 脚本，UTF-8 编码不得超过 64,000 字节。';
          void nextTick(() => document.getElementById('evaluation-python-source')?.focus());
          return undefined;
        }
        const {apiVersion, runtime, receiptPrefix} = plan.judge;
        plan = {...plan, judge: {kind: 'python', source, apiVersion, runtime, receiptPrefix}};
      }
      try {
        const rendererRules: unknown = JSON.parse(rulesJson.value);
        if (!jsonObject(rendererRules)) throw new Error();
        plan = {...plan, renderer: {...plan.renderer, rules: rendererRules}};
      } catch {
        invalidRules.value = '请输入 JSON 对象。没有规则时可填写 {}。';
        rendererExpanded.value = true;
        void nextTick(() => document.getElementById('evaluation-renderer-rules')?.focus());
        return undefined;
      }
      if (plan.tools.mode !== 'custom') return { ...plan, tools: { mode: plan.tools.mode, definitions: [] } };
      try {
        const definitions: unknown = JSON.parse(toolJson.value);
        if (!Array.isArray(definitions)) throw new Error();
        invalidTools.value = '';
        return { ...plan, tools: { mode: 'custom', definitions } };
      } catch {
        invalidTools.value = '请输入由工具定义组成的 JSON 数组。';
        void nextTick(() => document.getElementById('evaluation-custom-tools')?.focus());
        return undefined;
      }
    }

    async function submit(kind: 'save' | 'preview' | 'trial') {
      if (blocked.value) return;
      error.value = '';
      if (kind !== 'save') preview.value = undefined;
      if (kind === 'save' && !draft.value.name.trim()) {
        invalidName.value = '请输入方案名称。';
        void nextTick(() => document.getElementById('evaluation-plan-name')?.focus());
        return;
      }
      const plan = planFromForm();
      if (!plan) return;
      const sample = Number(row.value);
      if (kind !== 'save' && (!/^\d+$/.test(row.value) || sample < 1 || sample > rows.value)) {
        invalidRow.value = `请输入 1 至 ${number.format(rows.value)} 的样本序号。`;
        void nextTick(() => document.getElementById('evaluation-preview-row')?.focus());
        return;
      }
      if (kind === 'trial') {
        try {
          const turns: unknown = JSON.parse(trialJson.value);
          if (!Array.isArray(turns) || turns.length > 6 || turns.some(turn =>
            !jsonObject(turn) || !jsonObject(turn.message) || turn.message.role !== 'assistant' ||
            typeof turn.finish_reason !== 'string')) throw new Error();
        } catch {
          invalidTrial.value = '请填写最多 6 轮的 JSON 数组，每轮须包含 assistant 消息与 finish_reason。';
          void nextTick(() => document.getElementById('evaluation-trial-json')?.focus());
          return;
        }
      }
      request.value = kind;
      feedback.value = '';
      try {
        if (kind !== 'save') {
          preview.value = await props.onPreview(plan, sample, kind === 'trial' ? trialJson.value : undefined);
        } else {
          draft.value = await props.onSave(plan);
          toolJson.value = JSON.stringify(draft.value.tools.definitions, null, 2);
          rulesJson.value = JSON.stringify(draft.value.renderer.rules ?? {}, null, 2);
          baseline.value = formState();
          feedback.value = `已保存第 ${draft.value.revision} 版。`;
        }
      } catch (cause) {
        error.value = cause instanceof ApiError ? cause.message : kind === 'save' ? '无法保存方案，请重试。' : kind === 'trial' ? '无法试判，请重试。' : '无法预览样本，请重试。';
      } finally {
        request.value = undefined;
      }
    }

    function downloadSource(source: string) {
      const link = document.createElement('a');
      const url = URL.createObjectURL(new Blob([source], {type: 'text/plain;charset=utf-8'}));
      link.href = url;
      link.download = 'judge.py';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    function pythonFields(judge: PythonJudge) {
      return <>
        <FInput id="evaluation-python-source" label="Python 脚本" name="evaluationPythonSource"
          type="textarea" minRows={8} maxRows={18} autoGrow spellcheck={false} autocomplete="off"
          modelValue={judge.source} error={invalidSource.value || undefined} disabled={locked.value}
          onUpdate:modelValue={updateSource}/>
        <div class="row">
          <input type="file" accept=".py" hidden ref={pythonFile} onChange={importPython}/>
          <FButton variant="secondary" size="sm" loading={importing.value} disabled={locked.value}
            onClick={() => pythonFile.value?.click()}>导入 .py 文件</FButton>
          <FButton variant="secondary" size="sm" disabled={locked.value || !judge.source}
            onClick={() => downloadSource(judge.source)}>下载 .py 文件</FButton>
          <span class="muted inline-facts" translate="no"><span>API v{judge.apiVersion}</span><span>{judge.runtime}</span></span>
        </div>
        <TrainerDisclosure summary="Python API">
          <div class="stack">
            <p><code translate="no">judge(case)</code> 可返回布尔值、<code translate="no">Result.pass_()</code> 或 <code translate="no">Result.fail(reason)</code>。要逐项计分，用 <code translate="no">Result.compare(expected, actual, ordered=False)</code> 比较两个字符串列表。</p>
            <p><code translate="no">case.source</code> 是样本原文。<code translate="no">case.messages</code>、<code translate="no">case.tools</code> 和 <code translate="no">case.turns</code> 是字典列表。</p>
            <p><code translate="no">case.expected</code> 和 <code translate="no">case.actual</code> 提供 <code translate="no">content</code>（文本或 None）和 <code translate="no">tool_calls</code>。调用提供 <code translate="no">name</code> 和 <code translate="no">arguments</code>（解码后的字典或 None）。</p>
            <p>可选的 <code translate="no">validate_call(request, call)</code> 返回布尔值，决定是否发送模拟回执。<code translate="no">reference(case)</code> 可返回包含 <code translate="no">expectedValues</code> 与可选 <code translate="no">referenceCalls</code> 的字典，供预览。需要在报告复核时展示参考调用，可在 judge 中将 referenceCalls 一起返回。</p>
          </div>
        </TrainerDisclosure>
      </>;
    }

    function judgeFields(judge: EvaluationPlan['judge']) {
      const rule = rules[judge.kind];
      return <>
        <FSelect label="判题方式" name="evaluationJudge" options={judgeOptions} modelValue={judge.kind} disabled={locked.value}
          onUpdate:modelValue={value => {
            const option = judgeOptions.find(item => item.value === value);
            if (!option || option.value === judge.kind) return;
            invalidSource.value = '';
            const {receiptPrefix} = judge;
            if (judge.kind === 'python') pythonSource = judge.source;
            else builtin = judge;
            const nextJudge: EvaluationPlan['judge'] = option.value === 'python'
              ? {kind: 'python', source: pythonSource, apiVersion: 1, runtime: 'cpython-wasi-3.13', receiptPrefix}
              : {...builtin, kind: option.value, receiptPrefix};
            change({judge: nextJudge});
          }}/>
        <p class="muted">{rule.explanation}</p>
        {judge.kind === 'python' ? pythonFields(judge) : <>
          {rules[judge.kind].options.length > 0 && <div class="row">
            {rules[judge.kind].options.map(key => <FCheckbox key={key} label={toggles[key]} modelValue={judge[key]}
              disabled={locked.value} onUpdate:modelValue={value => change({judge: {...judge, [key]: value}})}/>)}
          </div>}
          <FCheckbox label={toggles.requireCompletion} description={completionRule} modelValue={judge.requireCompletion}
            disabled={locked.value} onUpdate:modelValue={requireCompletion => change({judge: {...judge, requireCompletion}})}/>
        </>}
      </>;
    }

    return () => {
      const plan = draft.value;
      const sample = preview.value;
      const disabled = locked.value;
      return <>
        <FDialog {...cancelEvent} class="evaluation-dialog evaluation-plan-dialog" modelValue title={plan.id ? '编辑评测方案' : '新建评测方案'}
          closeLabel="关闭对话框" dismissible={!request.value && !importing.value} onUpdate:modelValue={open => { if (!open) close(); }}
          v-slots={{actions: () => <>
            <FButton variant="secondary" disabled={!!request.value || importing.value} onClick={close}>关闭</FButton>
            <FButton disabled={blocked.value || !dirty.value && !!plan.id} loading={request.value === 'save'} onClick={() => submit('save')}>保存方案</FButton>
          </>}}>
          <div class="stack evaluation-dialog-body">
            <section class="stack evaluation-plan-section">
              <h3>样本范围</h3>
              <FInput id="evaluation-plan-name" label="方案名称" name="evaluationPlanName" maxlength={80} modelValue={plan.name}
                error={invalidName.value || undefined} disabled={disabled} autocomplete="off"
                onUpdate:modelValue={name => { invalidName.value = ''; change({name}); }}/>
              <div class="grid-2">
                <CatalogSelect label="评测数据集" name="evaluationDataset" placeholder="选择数据集…" modelValue={plan.dataset} disabled={disabled}
                  list={datasets} format={(item: EvaluationDataset & {duplicateName?: boolean}) => ({
                    value: item.id, label: item.name, duplicateName: item.duplicateName,
                  })} onUpdate:modelValue={chooseDataset}/>
                <FSelect label="数据划分" name="evaluationSplit" modelValue={plan.split} disabled={disabled || !dataset.value}
                  options={splitOptions.map(option => {
                    const total = dataset.value?.counts[option.value] ?? 0;
                    const detail = `${number.format(total)} 条`;
                    return {...option, title: option.label, detail, label: `${option.label} ${detail}`, disabled: total === 0};
                  })} v-slots={{option: optionFacts, value: optionFacts}} onUpdate:modelValue={value => {
                      const option = splitOptions.find(item => item.value === value);
                      if (option) { change({split: option.value}); row.value = '1'; }
                    }}/>
              </div>
              {datasets.error.value && <FAlert tone="danger" v-slots={{actions: () =>
                <FButton variant="secondary" onClick={datasets.reload}>重试</FButton>}}>{datasets.error.value}</FAlert>}
              {datasets.data.value?.count === 0 && <p>请先在<a href="/?page=datasets">数据集</a>中准备评测样本。</p>}
              {plan.dataset && datasets.data.value && !dataset.value && <FAlert tone="warning">此方案的数据集已不可用，请重新选择。</FAlert>}
              {dataset.value && <p class="muted">数据集版本 {plan.datasetRevision}</p>}
              {stale.value && dataset.value && <FAlert tone="warning" v-slots={{actions: () =>
                <FButton variant="secondary" size="sm" disabled={disabled} onClick={() => chooseDataset(plan.dataset)}>更新数据集版本</FButton>}}>
                数据集已更新到第 {dataset.value.revision} 版。
              </FAlert>}
            </section>
            <section class="stack evaluation-plan-section">
              <h3>模型输入</h3>
              <FSelect label="输入格式" name="evaluationInputMode" options={inputOptions} modelValue={plan.renderer.numberLines ? 'numbered' : 'plain'}
                disabled={disabled} onUpdate:modelValue={value => updateRenderer({numberLines: value === 'numbered'})}/>
              <FInput label="用户消息模板" name="evaluationTemplate" type="textarea" autoGrow minRows={2} maxRows={8} maxlength={32000} spellcheck={false} autocomplete="off"
                hint="用 {{input}} 表示样本原文或添加行号后的文本。" modelValue={plan.renderer.template}
                disabled={disabled} onUpdate:modelValue={template => updateRenderer({template})}/>
              <FInput label="系统消息（可选）" name="evaluationSystem" type="textarea" autoGrow minRows={2} maxRows={8} maxlength={32000} spellcheck={false} autocomplete="off"
                hint="留空时使用样本的系统消息。可在高级渲染规则中定义模板变量。" modelValue={plan.renderer.system}
                disabled={disabled} onUpdate:modelValue={system => updateRenderer({system})}/>
              <TrainerDisclosure summary="高级渲染规则" open={rendererExpanded.value}
                onToggle={(event: Event) => { rendererExpanded.value = (event.currentTarget as HTMLDetailsElement).open; }}>
                <div class="stack">
                  <FInput id="evaluation-renderer-rules" label="渲染规则（JSON）" name="evaluationRendererRules"
                    type="textarea" autoGrow minRows={3} maxRows={10} spellcheck={false} autocomplete="off"
                    modelValue={rulesJson.value} error={invalidRules.value || undefined} disabled={disabled}
                    hint="systemVariables 可按样本系统消息的完整一行设置模板变量。fieldMarkers 可显式标记文本中符合条件的字段。"
                    onUpdate:modelValue={value => { rulesJson.value = value; invalidRules.value = ''; clearFeedback(); }}/>
                  <p class="muted">示例规则为模板中的 {'{{tone}}'} 提供默认值，并在样本系统消息包含指定整行时改用对应值。</p>
                  {evaluationCode(rendererExample, '渲染规则示例')}
                </div>
              </TrainerDisclosure>
            </section>
            <section class="stack evaluation-plan-section">
              <h3>工具</h3>
              <FSelect label="工具来源" name="evaluationTools" options={toolOptions} modelValue={plan.tools.mode} disabled={disabled}
                onUpdate:modelValue={value => {
                  const option = toolOptions.find(item => item.value === value);
                  if (option) { invalidTools.value = ''; change({tools: {...plan.tools, mode: option.value}}); }
                }}/>
              {plan.tools.mode === 'custom' && <FInput id="evaluation-custom-tools" label="自定义工具（JSON）" name="evaluationToolDefinitions"
                type="textarea" autoGrow minRows={4} maxRows={12} spellcheck={false} autocomplete="off" modelValue={toolJson.value}
                error={invalidTools.value || undefined} disabled={disabled}
                hint="填写 OpenAI 格式的函数定义数组。"
                onUpdate:modelValue={value => { toolJson.value = value; invalidTools.value = ''; clearFeedback(); }}/>}
              {replayEnabled(plan) && <FInput label="模拟回执前缀" name="evaluationReceiptPrefix"
                hint="工具不会实际执行。留空时只返回编号。"
                modelValue={plan.judge.receiptPrefix} disabled={disabled} spellcheck={false} autocomplete="off" maxlength={32}
                onUpdate:modelValue={receiptPrefix => change({judge: {...plan.judge, receiptPrefix}})}/>}
            </section>
            <section class="stack evaluation-plan-section"><h3>判题规则</h3>{judgeFields(plan.judge)}</section>
            <section class="stack evaluation-plan-section">
              <h3>评测记录</h3>
              <FCheckbox label="保存逐条详情" description={savedDetailsNote} modelValue={plan.saveDetails} disabled={disabled}
                onUpdate:modelValue={saveDetails => change({saveDetails})}/>
              <p class="muted">关闭时，{temporaryDetailsNote}</p>
            </section>
            <section class="stack evaluation-plan-section">
              <h3>预览样本</h3>
              <div class="row evaluation-picker">
                <FInput id="evaluation-preview-row" label="样本序号" name="evaluationPreviewRow" inputmode="numeric" maxlength={6} autocomplete="off"
                  modelValue={row.value} error={invalidRow.value || undefined} disabled={disabled}
                  onUpdate:modelValue={value => { row.value = value; invalidRow.value = ''; preview.value = undefined; }}/>
                <FButton variant="secondary" loading={request.value === 'preview'} disabled={blocked.value} onClick={() => submit('preview')}>生成预览</FButton>
              </div>
              {plan.judge.kind === 'python' && <>
                <FInput id="evaluation-trial-json" label="试判响应（JSON）" name="evaluationTrialJson" type="textarea"
                  autoGrow minRows={2} maxRows={8} autocomplete="off" spellcheck={false} disabled={disabled}
                  modelValue={trialJson.value} error={invalidTrial.value || undefined}
                  hint="每轮填写一条 OpenAI choice，保留原始 finish_reason。填 [] 表示没有收到回复。"
                  onUpdate:modelValue={value => { trialJson.value = value; invalidTrial.value = ''; clearFeedback(); }}/>
                <TrainerDisclosure summary="试判响应格式">{evaluationCode(trialExample, '试判响应示例')}</TrainerDisclosure>
                <div class="row"><FButton variant="secondary" loading={request.value === 'trial'}
                  disabled={blocked.value} onClick={() => submit('trial')}>试判样本</FButton></div>
              </>}
              {sample && <div class="stack" aria-label="样本预览" role="region">
                <p role="status">第 {row.value} 条 / 共 {number.format(sample.total)} 条</p>
                {sample.trial && <section class="stack" aria-label="试判结果">
                  <h4>试判结果</h4>
                  <p role="status" class="inline-facts"><span>{sample.trial.matched ? '通过' : '未通过'}</span>{' '}
                    {sample.trial.compared && <span>命中 {sample.trial.hit} / {sample.trial.expected}</span>}</p>
                  {sample.trial.reason && evaluationCode(sample.trial.reason, '判题说明')}
                  {!!sample.trial.expectedKeys.length &&
                    <div><h5>判题标注</h5>{evaluationCode(JSON.stringify(sample.trial.expectedKeys, null, 2), '判题标注')}</div>}
                  {sample.trial.items && sample.trial.calls.map((call, index) => call.error &&
                    <p key={index} class="inline-facts"><span>调用 {index + 1}</span><span>{callError(call.error)}</span></p>)}
                  {(sample.trial.items ?? sample.trial.calls).map((item, index) => {
                    const label = sample.trial?.items ? '比较项' : '调用';
                    return <div class="evaluation-result" key={index}>
                      <div class="inline-facts"><strong>{label} {index + 1}</strong>{item.outcome && <span>{callOutcome(item.outcome)}</span>}</div>
                      {item.targetIndex !== undefined && <p>对应标注 {item.targetIndex + 1}</p>}
                      {item.error && <p>{callError(item.error)}</p>}
                      {item.value !== null && evaluationCode(JSON.stringify(item.value), `${label} ${index + 1} 的比较值`)}
                    </div>;
                  })}
                </section>}
                <h4>发送给模型的消息</h4>
                {sample.messages.map((message, index) => messageBody(message, `消息 ${index + 1}`))}
                {!!sample.tools.length && <TrainerDisclosure summary="发送给模型的工具定义">{evaluationCode(JSON.stringify(sample.tools, null, 2), '工具定义')}</TrainerDisclosure>}
                <h4>{referenceTitle(sample)}</h4>
                {referenceBody(sample)}
                {originalTargets(sample)}
                {!sample.trial && sample.expectedValues.length > 0 && !sameTextTarget(sample) && <TrainerDisclosure summary="判题标注" open={!!sample.referenceError}>
                  {evaluationCode(JSON.stringify(sample.expectedValues, null, 2), '判题标注')}
                </TrainerDisclosure>}
                <TrainerDisclosure summary="样本原文">{evaluationCode(sample.source, '样本原文')}</TrainerDisclosure>
              </div>}
            </section>
            {error.value && <FAlert tone="danger" aria-live="polite">{error.value}</FAlert>}
            {feedback.value && <p role="status">{feedback.value}</p>}
          </div>
        </FDialog>
        {discard.value && <FDialog modelValue title="放弃未保存的修改？" closeLabel="关闭确认"
          onUpdate:modelValue={open => { discard.value = open; }}
          v-slots={{ actions: () => <>
            <FButton variant="secondary" onClick={() => { discard.value = false; }}>继续编辑</FButton>
            <FButton variant="danger" onClick={props.onClose}>放弃修改</FButton>
          </> }}/>}
      </>;
    };
  },
});
