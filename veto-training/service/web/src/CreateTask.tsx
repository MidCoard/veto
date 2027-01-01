import { usePage } from './browse';
import CatalogSelect from './CatalogSelect';
import { FAlert, FButton, FDialog, FInput, FSelect } from '@focess/ui';
import TrainerDisclosure from './TrainerDisclosure';
import { computed, defineComponent, nextTick, onBeforeUnmount, onMounted, ref, useId, watch, type PropType } from 'vue';
import { action, ApiError, fields, formats, type Asset, type Dataset, type Template, type Profile, type Settings, type Snapshot } from './api';

export const Parameters = defineComponent({
  props: { settings: { type: Object as PropType<Settings>, required: true } },
  setup(props) {
    function displayValue(key: string) {
      const value = props.settings[key];
      if (!value) return '—';
      if (key === 'prompt.format') return formats[value as keyof typeof formats] || value;
      if (key === 'early.stopping.patience') return value === '0' ? '关闭（固定轮数）' : `${value} 轮`;
      return value;
    }

    return () => (
      <dl class="grid-2 task-parameters">
        {fields.map(({ key, label }, index) => (
          <div key={key} class={index < 4 ? 'task-parameter-path' : undefined}>
            <dt class="muted">{label}</dt>
            <dd>{displayValue(key)}</dd>
          </div>
        ))}
      </dl>
    );
  },
});

export default defineComponent({
  props: {
    profile: Object as PropType<Profile>,
    snapshot: { type: Object as PropType<Snapshot>, required: true },
    onSaved: { type: Function as PropType<() => Promise<void>>, required: true },
    onClose: { type: Function as PropType<() => void>, required: true },
  },
  setup(props) {
    const name = ref(props.profile?.name || '');
    const values = ref<Settings>({ ...props.profile?.settings, ...(props.profile ? {} : { 'output.directory': '' }) });
    const template = ref('');
    const templates = usePage<Template>('训练模板', () => !props.profile
      ? {kind:'templates', selected:template.value} : undefined);
    const errors = ref<Record<string, string>>({});
    const error = ref('');
    const pending = ref(false);
    const originalDataset = computed(() => props.profile?.datasetId
      ? {id:props.profile.datasetId, archived:props.profile.datasetArchived} : undefined);
    const dataset = ref(!originalDataset.value?.archived && originalDataset.value?.id || '');
    const datasets = usePage<Dataset>('训练数据集', () => ({kind:'datasets', selected:dataset.value}));
    const availableDatasets = computed(() => {
      const page = datasets.data.value;
      return page?.selected ? [...page.items, page.selected] : page?.items ?? [];
    });
    watch(templates.data, result => {
      const first = result?.items[0];
      if (template.value || !first) return;
      template.value = first.id;
      values.value = {...first.settings, 'output.directory':''};
      dataset.value = first.defaultDataset?.id ?? '';
    });
    const rebind = ref(!props.profile);
    const advanced = ref(false);
    const dirty = ref(false);
    const discard = ref(false);
    const formId = useId();
    const opener = document.activeElement;
    const dynamic = computed(() => Number(values.value['early.stopping.patience'] || 0) > 0);
    const effectiveBatch = computed(() => Number(values.value['batch.size']) * Number(values.value['accumulation.steps']));
    const modelPath = computed(() => values.value['base.model'] || '');
    const models = usePage<Asset>('训练模型', () => ({kind:'trainingModels', selected:modelPath.value}));
    const fieldId = (key: string) => `${formId}-${key}`;

    function warn(event: BeforeUnloadEvent) {
      if (dirty.value) {
        event.preventDefault();
        event.returnValue = '';
      }
    }

    onMounted(() => window.addEventListener('beforeunload', warn));
    onBeforeUnmount(() => {
      window.removeEventListener('beforeunload', warn);
      void nextTick(() => {
        if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
      });
    });

    function close() {
      if (pending.value) return;
      if (dirty.value) discard.value = true;
      else props.onClose();
    }

    function update(key: string, value: string) {
      dirty.value = true;
      values.value[key] = value;
      delete errors.value[key];
    }

    function selectTemplate(id: string) {
      const next = templates.data.value?.items.find(item => item.id === id);
      if (!next) return;
      template.value = next.id;
      dataset.value = next.defaultDataset?.id ?? '';
      values.value = { ...next.settings, 'output.directory': '' };
      if (!name.value.trim()) name.value = next.name;
      dirty.value = true;
      errors.value = {};
    }

    function selectDataset(id: string) {
      const next = availableDatasets.value.find(item => item.id === id);
      if (!next) return;
      dataset.value = id;
      update('prompt.format', next.format);
      rebind.value = true;
      delete errors.value.dataset;
    }

    function focus(key: string) {
      if (fields.some(field => field.key === key && field.min !== undefined)) advanced.value = true;
      void nextTick(() => document.getElementById(fieldId(key))?.focus());
    }

    async function save(event: Event) {
      event.preventDefault();
      if (pending.value) return;
      const issues: Record<string, string> = {};
      if (!name.value.trim()) issues.name = '请输入任务名称';
      const selected = availableDatasets.value.find(item => item.id === dataset.value);
      if (rebind.value && !selected) issues.dataset = '请选择数据集';
      for (const field of fields) {
        if (['training.data', 'validation.data', 'prompt.format'].includes(field.key)) continue;
        const value = values.value[field.key];
        if (!value?.trim()) {
          issues[field.key] = '请填写此项';
        } else if (field.min !== undefined) {
          const number = Number(value);
          if (!Number.isFinite(number) || number < field.min || number > field.max! || (!field.step && !Number.isInteger(number))) {
            issues[field.key] = '请输入允许范围内的数值';
          }
        }
      }
      errors.value = issues;
      const first = Object.keys(issues)[0];
      if (first) {
        focus(first);
        return;
      }
      pending.value = true;
      error.value = '';
      try {
        const binding = rebind.value && selected;
        const settings = binding ? { ...values.value, 'prompt.format': binding.format } : values.value;
        await action(props.snapshot, props.profile ? `profiles/${props.profile.id}/update` : 'profiles/create', {
          name: name.value, settings, template: template.value,
          ...(binding ? {dataset: binding.id, datasetRevision: binding.revision} : {}),
        });
        dirty.value = false;
        await props.onSaved();
        props.onClose();
      } catch (cause) {
        if (cause instanceof ApiError && cause.field) {
          errors.value = { [cause.field]: cause.message };
          focus(cause.field);
        }
        if (!(cause instanceof ApiError && cause.field && document.getElementById(fieldId(cause.field)))) {
          error.value = cause instanceof Error ? cause.message : '保存失败';
        }
      } finally {
        pending.value = false;
      }
    }

    function numericInput(field: typeof fields[number]) {
      const label = field.key === 'epochs' && dynamic.value ? '最大训练轮数（Epoch）' : field.label;
      return <FInput key={field.key} id={fieldId(field.key)} name={field.key} label={label}
        type="number" min={field.min} max={field.max} step={field.step || 1} autocomplete="off"
        modelValue={values.value[field.key] || ''} error={errors.value[field.key]} disabled={pending.value}
        onUpdate:modelValue={value => update(field.key, value)} />;
    }

    function selectError(key: string) {
      return errors.value[key] && <small id={`${fieldId(key)}-error`} role="alert">{errors.value[key]}</small>;
    }

    return () => (
      <>
        <FDialog title={props.profile ? '编辑任务' : '创建任务'} closeLabel="关闭" modelValue={true}
          class="task-dialog"
          dismissible={!pending.value}
          {...{onCancel: (event: Event) => { event.preventDefault(); close(); }}}
          onUpdate:modelValue={open => { if (!open) close(); }}
          v-slots={{ actions: () => <>
            <FButton variant="secondary" onClick={close} disabled={pending.value}>取消</FButton>
            <FButton type="submit" form={formId} loading={pending.value}>{pending.value ? '保存中…' : '保存任务'}</FButton>
          </> }}>
          <form id={formId} class="stack" novalidate onSubmit={save}>
            {error.value && <FAlert tone="danger">{error.value}</FAlert>}
            <section class="stack">
              {!props.profile && <CatalogSelect label="训练模板" modelValue={template.value} disabled={pending.value}
                list={templates} format={(item:Template) => ({value:item.id, label:item.name, duplicateName:item.duplicateName})}
                onUpdate:modelValue={selectTemplate} />}
              <FInput id={fieldId('name')} name="name" label="任务名称" maxlength={80} autocomplete="off"
                modelValue={name.value} disabled={pending.value} error={errors.value.name}
                onUpdate:modelValue={value => { name.value = value; dirty.value = true; delete errors.value.name; }} />
              <div>
                <CatalogSelect id={fieldId('base.model')} label="训练模型" name="base.model" list={models}
                  format={(item:Asset) => ({value:item.path, label:item.name, path:item.path, duplicateName:item.duplicateName})}
                  placeholder={modelPath.value ? '当前模型（未登记）' : models.data.value?.count ? '请选择模型' : '暂无已登记模型'}
                  modelValue={models.data.value?.selected?.path ?? modelPath.value} disabled={pending.value}
                  aria-invalid={!!errors.value['base.model']}
                  aria-describedby={errors.value['base.model'] ? `${fieldId('base.model')}-error` : undefined}
                  onUpdate:modelValue={value => update('base.model', value)} />
                {selectError('base.model')}
              </div>
              <div>
                <CatalogSelect id={fieldId('dataset')} label="训练数据集" name="dataset" placeholder={props.profile && !rebind.value ? '保留原任务数据' : '请选择数据集'}
                  list={datasets} format={(item:Dataset) => ({value:item.id, label:item.name, duplicateName:item.duplicateName})}
                  modelValue={dataset.value} disabled={pending.value} aria-invalid={!!errors.value.dataset}
                  aria-describedby={errors.value.dataset ? `${fieldId('dataset')}-error` : undefined}
                  onUpdate:modelValue={selectDataset} />
                {selectError('dataset')}
                {props.profile && (rebind.value
                  ? <small class="muted">保存时将使用所选数据集当前版本生成快照。</small>
                  : originalDataset.value && <div class="row">
                    <small class="muted">继续使用任务已有快照{originalDataset.value.archived ? '（来源已归档）' : ''}。</small>
                    {!originalDataset.value.archived && <FButton type="button" size="sm" variant="ghost" disabled={pending.value} onClick={() => selectDataset(originalDataset.value!.id)}>使用当前版本</FButton>}
                  </div>)}
              </div>
              <FInput id={fieldId('output.directory')} name="output.directory" label="输出目录"
                maxlength={1024} autocomplete="off" spellcheck={false} modelValue={values.value['output.directory'] || ''}
                disabled={pending.value} error={errors.value['output.directory']}
                onUpdate:modelValue={value => update('output.directory', value)} />
            </section>
            <TrainerDisclosure open={advanced.value} onToggle={(event: Event) => {
              advanced.value = (event.currentTarget as HTMLDetailsElement).open;
            }} v-slots={{ summary: () => <>
              <span class="inline-facts"><strong>训练参数</strong>
                <span class="muted">{values.value.epochs || '—'} 轮</span><span class="muted">有效批大小 {effectiveBatch.value || '—'}</span>
                <span class="muted">{dynamic.value ? '提前停止' : '固定轮数'}</span></span>
            </> }}>
              <div class="stack">
                <FSelect label="训练策略" modelValue={dynamic.value ? 'dynamic' : 'fixed'} disabled={pending.value}
                  options={[{ value: 'fixed', label: '固定轮数' }, { value: 'dynamic', label: '提前停止' }]}
                  onUpdate:modelValue={value => update('early.stopping.patience', value === 'dynamic'
                    ? (dynamic.value ? values.value['early.stopping.patience'] : '3')
                    : '0')} />
                {Number.isFinite(effectiveBatch.value) && effectiveBatch.value > 0 &&
                  <p class="muted">每次更新用 {effectiveBatch.value} 条样本（{values.value['batch.size']} × {values.value['accumulation.steps']}）。</p>}
                <div class="grid-2">
                  {fields.filter(field => field.min !== undefined && (dynamic.value || field.key !== 'early.stopping.patience')).map(numericInput)}
                </div>
              </div>
            </TrainerDisclosure>
          </form>
        </FDialog>
        <FDialog title="放弃未保存的修改？" closeLabel="关闭确认" modelValue={discard.value}
          onUpdate:modelValue={open => { discard.value = open; }}
          v-slots={{ actions: () => <>
            <FButton variant="secondary" onClick={() => { discard.value = false; }}>继续编辑</FButton>
            <FButton variant="danger" onClick={props.onClose}>放弃修改</FButton>
          </> }} />
      </>
    );
  },
});
