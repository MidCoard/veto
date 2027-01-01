import { FAlert, FButton, FDialog, FInput } from '@focess/ui';
import { computed, defineComponent, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, useId, watch, type PropType } from 'vue';
import { action, ApiError, type Snapshot } from './api';

const inputSlot = '{{input}}';
const count = new Intl.NumberFormat('zh-CN');
type Configuration = { datasetRevision: number; name: string; template: string; instruction: string };
type Preview = { system: string; user: string; counts: { train: number; validation: number } };
type Field = 'name' | 'template' | 'instruction';

export default defineComponent({
  props: {
    snapshot: {type: Object as PropType<Snapshot>, required: true},
    datasetId: {type: String, required: true},
    datasetName: {type: String, required: true},
    revision: Number,
    disabled: Boolean,
    onClose: {type: Function as PropType<() => void>, required: true},
    onCreated: {type: Function as PropType<(id: string) => void>, required: true},
  },
  setup(props) {
    const name = ref(''), template = ref(inputSlot), instruction = ref('');
    const preview = shallowRef<{configuration: Configuration; sample: Preview}>();
    const request = ref<'preview' | 'create'>();
    const fieldErrors = shallowRef<Partial<Record<Field, string>>>({});
    const requestError = ref('');
    const discard = ref(false);
    const id = useId();
    const dirty = computed(() => name.value !== '' || template.value !== inputSlot || instruction.value !== '');
    const blocked = computed(() => props.disabled || !!request.value || props.revision === undefined);
    const confirmed = computed(() => {
      const config = preview.value?.configuration;
      return config !== undefined && config.datasetRevision === props.revision && config.name === name.value &&
        config.template === template.value && config.instruction === instruction.value;
    });

    watch(() => props.revision, () => {
      if (preview.value) requestError.value = '源数据集已更新，请重新预览。';
      preview.value = undefined;
    });

    function warn(event: BeforeUnloadEvent) {
      if (!dirty.value) return;
      event.preventDefault();
      event.returnValue = '';
    }

    onMounted(() => window.addEventListener('beforeunload', warn));
    onBeforeUnmount(() => window.removeEventListener('beforeunload', warn));

    function edit(field: Field, value: string) {
      ({name, template, instruction})[field].value = value;
      fieldErrors.value = {...fieldErrors.value, [field]: undefined};
      requestError.value = '';
      preview.value = undefined;
    }

    function dismiss() {
      if (request.value) return;
      if (discard.value) continueEditing();
      else if (dirty.value) discard.value = true;
      else props.onClose();
    }

    function continueEditing() {
      discard.value = false;
      void nextTick(() => document.getElementById(`${id}-name`)?.focus());
    }

    function validate(): Configuration | undefined {
      const datasetRevision = props.revision;
      if (datasetRevision === undefined) return undefined;
      const errors: Partial<Record<Field, string>> = {};
      if (!name.value.trim()) errors.name = '请输入副本名称。';
      if (template.value.split(inputSlot).length !== 2) errors.template = '原模板须恰好包含一个 {{input}}。';
      if (!instruction.value.trim()) errors.instruction = '请输入追加的系统指令。';
      fieldErrors.value = errors;
      const first = Object.keys(errors)[0];
      if (first) {
        void nextTick(() => document.getElementById(`${id}-${first}`)?.focus());
        return undefined;
      }
      return {datasetRevision, name: name.value, template: template.value, instruction: instruction.value};
    }

    function failure(error: unknown, defaultMessage: string) {
      requestError.value = error instanceof ApiError ? error.message : defaultMessage;
    }

    async function showPreview() {
      if (blocked.value) return;
      const config = validate();
      if (!config) return;
      requestError.value = '';
      preview.value = undefined;
      request.value = 'preview';
      try {
        const {datasetRevision, template, instruction} = config;
        const sample: Preview = await action(props.snapshot, `datasets/${props.datasetId}/derive_preview`, {datasetRevision, template, instruction});
        if (props.revision === datasetRevision) preview.value = {configuration: config, sample};
        else requestError.value = '源数据集已更新，请重新预览。';
      } catch (error) {
        failure(error, '无法预览副本，请重试。');
      } finally {
        request.value = undefined;
      }
    }

    async function createCopy() {
      const config = preview.value?.configuration;
      if (blocked.value || !confirmed.value || !config) return;
      requestError.value = '';
      request.value = 'create';
      try {
        const result: {id: string; revision: number} = await action(props.snapshot, `datasets/${props.datasetId}/derive`, config);
        props.onCreated(result.id);
      } catch (error) {
        failure(error, '无法创建副本，请重试。');
      } finally {
        request.value = undefined;
      }
    }

    return () => {
      const sample = preview.value?.sample;
      return <FDialog modelValue title="创建训练副本" closeLabel="关闭窗口" dismissible={!request.value} class="dataset-dialog dataset-dialog-wide"
        {...{onCancel: (event: Event) => { event.preventDefault(); dismiss(); }}}
        onUpdate:modelValue={open => { if (!open) dismiss(); }}
        v-slots={{actions: () => discard.value ? <>
          <FButton onClick={continueEditing}>继续编辑</FButton>
          <FButton variant="danger" onClick={props.onClose}>放弃并关闭</FButton>
        </> : <>
          <FButton variant="secondary" disabled={!!request.value} onClick={dismiss}>取消</FButton>
          <FButton variant="secondary" disabled={blocked.value} loading={request.value === 'preview'} onClick={showPreview}>预览副本</FButton>
          <FButton disabled={blocked.value || !confirmed.value} loading={request.value === 'create'} onClick={createCopy}>创建副本</FButton>
        </>}}>
        {discard.value ? <FAlert tone="warning">放弃未保存的修改？</FAlert> : <div class="stack">
          <p>从 <strong translate="no">{props.datasetName}</strong> 复制已启用的训练和验证文件。更改只应用到新副本。</p>
          {props.revision === undefined && <FAlert tone="warning">源数据集已不可用。</FAlert>}
          <FInput id={`${id}-name`} name="derivedDatasetName" label="副本名称" maxlength={80} autocomplete="off"
            modelValue={name.value} error={fieldErrors.value.name} disabled={blocked.value} onUpdate:modelValue={value => edit('name', value)}/>
          <FInput id={`${id}-template`} name="sourceUserTemplate" label="原用户消息模板" type="textarea" autoGrow minRows={3} maxRows={10}
            maxlength={32000} autocomplete="off" spellcheck={false} modelValue={template.value} error={fieldErrors.value.template} disabled={blocked.value}
            hint="{{input}} 前后的文字须与原消息首尾完全一致，换行也算。副本保留 {{input}} 位置的内容。"
            onUpdate:modelValue={value => edit('template', value)}/>
          <FInput id={`${id}-instruction`} name="appendedSystemInstruction" label="追加的系统指令" type="textarea" autoGrow minRows={3} maxRows={10}
            maxlength={32000} autocomplete="off" spellcheck={false} modelValue={instruction.value} error={fieldErrors.value.instruction}
            disabled={blocked.value} onUpdate:modelValue={value => edit('instruction', value)}/>
          {requestError.value && <FAlert tone="danger" aria-live="polite">{requestError.value}</FAlert>}
          {confirmed.value && sample && <section class="stack" aria-label="训练副本预览">
            <h3>首条派生样本</h3>
            <p role="status">训练集 {count.format(sample.counts.train)} 条 · 验证集 {count.format(sample.counts.validation)} 条</p>
            <div><h4>系统消息</h4><pre class="sample-json sample-raw" role="region" aria-label="系统消息" translate="no">{sample.system}</pre></div>
            <div><h4>用户消息</h4><pre class="sample-json sample-raw" role="region" aria-label="用户消息" translate="no">{sample.user}</pre></div>
          </section>}
        </div>}
      </FDialog>;
    };
  },
});
