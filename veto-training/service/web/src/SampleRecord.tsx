import CatalogSelect, {type Choice} from './CatalogSelect';
import { computed, defineComponent, ref, useId, type PropType, type VNodeChild } from 'vue';
import { FButton, FDropdown, FIcon, FInput, FSegmented, FTag } from '@focess/ui';
import { refractor } from 'refractor';
import json from 'refractor/json';
import type { RootContent } from 'hast';
import MarkdownText from './MarkdownText';
import type {Loader, PageQuery, RecordPage} from './browse';
import './sample-record.css';

refractor.register(json);

export type Sample = Record<string, unknown>;
type Change = (value: Sample, valid: boolean) => void;
type LoadToolReferences = (request: PageQuery, signal: AbortSignal, exclude: readonly string[]) => Promise<RecordPage<Choice>>;
const roles = ['system', 'user', 'assistant', 'tool'].map((role) => ({ value: role, label: role }));
const recordProps = {
  record: { type: Object as PropType<Sample>, required: true },
  format: { type: String, required: true },
} as const;

function asSample(value: unknown): Sample {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Sample : {};
}

function entries(value: unknown): Sample[] {
  return Array.isArray(value) ? value as Sample[] : [];
}

function jsonToken(node: RootContent): VNodeChild {
  if (node.type === 'text') return node.value;
  if (node.type === 'element') return <span class={node.properties.className as string[]}>{node.children.map(jsonToken)}</span>;
  return null;
}

export const JsonSyntax = defineComponent({
  props: { value: null },
  setup(props) {
    const tokens = computed(() => refractor.highlight(JSON.stringify(props.value, null, 2) ?? '', 'json').children);
    return () => <pre class="sample-json" role="group" aria-label="JSON 语法预览" translate="no">{tokens.value.map(jsonToken)}</pre>;
  },
});

function ViewSwitch({ raw, onChange, full = false }: { raw: boolean; onChange: (next: boolean) => void; full?: boolean }) {
  return <FSegmented label="显示格式" modelValue={raw ? 'raw' : 'rendered'} options={[
    { value: 'rendered', label: '阅读' },
    { value: 'raw', label: full ? '完整 JSON' : '原文' },
  ]} onUpdate:modelValue={value => onChange(value === 'raw')} />;
}

function RawText({ value }: { value: unknown }) {
  return <pre class="sample-raw" role="group" aria-label="原始内容" translate="no">
    {typeof value === 'string' ? value : JSON.stringify(value, null, 2)}
  </pre>;
}

function RenderedText({ value }: { value: unknown }) {
  if (typeof value !== 'string') return <JsonSyntax value={value} />;
  const text = value.trim();
  if (text.startsWith('{') || text.startsWith('[')) {
    try {
      return <JsonSyntax value={JSON.parse(text)} />;
    } catch {
      // Render ordinary Markdown when the text is not a JSON document.
    }
  }
  return <MarkdownText content={value} />;
}

const TextValue = defineComponent({
  props: { label: { type: String, required: true }, value: null },
  setup(props) {
    const raw = ref(false);
    return () => <section class="sample-box">
      <div class="row sample-head">
        <strong>{props.label}</strong>
        <ViewSwitch raw={raw.value} onChange={value => raw.value = value} />
      </div>
      <div class="sample-body">{raw.value ? <RawText value={props.value} /> : <RenderedText value={props.value} />}</div>
    </section>;
  },
});

function emptyAssistant(message: Sample) {
  return message.role === 'assistant'
    && (message.content === null || typeof message.content === 'string' && !message.content.trim())
    && entries(message.tool_calls).length === 0;
}

function messagePreview(message: Sample) {
  if (emptyAssistant(message)) return '无需调用工具';
  const calls = entries(message.tool_calls);
  if (calls.length) return calls.map(call => String(asSample(asSample(call).function).name || '未知工具')).join('、');
  return typeof message.content === 'string' ? message.content.replace(/\s+/g, ' ').trim() || '无正文' : '无正文';
}

const ToolCall = defineComponent({
  props: { call: { type: Object as PropType<Sample>, required: true } },
  setup(props) {
    const raw = ref(false);
    return () => {
      const fn = asSample(props.call.function);
      return <section class="sample-box sample-call">
        <div class="row sample-head">
          <FTag color="primary">调用 {String(fn.name || '未知工具')}</FTag>
          <ViewSwitch raw={raw.value} onChange={value => raw.value = value} />
        </div>
        <div class="sample-body">
          {raw.value ? <RawText value={props.call} /> : <><strong>参数</strong><JsonSyntax value={fn.arguments ?? {}} /></>}
        </div>
      </section>;
    };
  },
});

function toolReferenceNames(record: Sample) {
  return Array.isArray(record.tool_refs) ? record.tool_refs.filter((name): name is string => typeof name === 'string') : [];
}

function ToolReferences({ record, source, loader, onChange }: {
  record: Sample;
  source?: PageQuery;
  loader?: Loader<Choice>;
  onChange?: (references: string[]) => void;
}) {
  const references = toolReferenceNames(record);
  if (!references.length && !onChange) return null;
  return <div class="row">
    <strong class="muted">工具引用</strong>
    {references.map((name, index) => onChange
      ? <FButton key={index} size="sm" variant="secondary" aria-label={`移除工具引用 ${name}`} onClick={() => onChange(references.filter(value => value !== name))}>{name} ×</FButton>
      : <FTag key={index} color="primary">{name}</FTag>)}
    {source && loader && onChange && <CatalogSelect label="添加工具引用" placeholder="添加引用" modelValue=""
      source={source} reloadKey={JSON.stringify(references)} loader={loader}
      onUpdate:modelValue={name => {
        if (name && !references.includes(name)) onChange([...references, name]);
      }} />}
  </div>;
}

const MessageView = defineComponent({
  props: { message: { type: Object as PropType<Sample>, required: true }, index: { type: Number, required: true } },
  setup(props) {
    const raw = ref(props.message.role === 'user');
    const expanded = ref(typeof props.message.content !== 'string' || props.message.content.length <= 240);
    const bodyId = useId();
    return () => {
      const message = props.message;
      const role = String(message.role || '');
      const calls = entries(message.tool_calls);
      const hasContent = typeof message.content === 'string' ? message.content.length > 0 : message.content != null;
      return <section class="sample-box sample-message" data-role={role}>
        <div class="row sample-head">
          <FTag color="muted">{role || '未知角色'}</FTag>
          {!expanded.value && <span class="sample-preview muted">{messagePreview(message)}</span>}
          <div class="row sample-actions">
            <ViewSwitch raw={raw.value} onChange={value => raw.value = value} />
            <FButton variant="ghost" size="sm" onClick={() => expanded.value = !expanded.value}
              aria-label={`展开或收起消息 ${props.index + 1}`} aria-expanded={expanded.value} aria-controls={bodyId}>
              {expanded.value ? '收起' : '展开'}
              <FIcon name="down" class="disclosure-chevron" aria-hidden="true"/>
            </FButton>
          </div>
        </div>
        <div id={bodyId} class="sample-body" hidden={!expanded.value}>
          {expanded.value && (raw.value ? <RawText value={message} /> : <div class="sample-stack">
            {emptyAssistant(message) ? <span class="muted">无需调用工具</span>
              : hasContent ? <div>{calls.length > 0 && <strong>内容</strong>}<RenderedText value={message.content} /></div>
              : calls.length === 0 && <span class="muted">无正文</span>}
            {calls.map((call, index) => <ToolCall key={index} call={asSample(call)} />)}
          </div>)}
        </div>
      </section>;
    };
  },
});

export const RecordView = defineComponent({
  props: recordProps,
  setup(props) {
    const raw = ref(false);
    return () => <div class="sample-stack">
      <div class="row sample-actions"><ViewSwitch full raw={raw.value} onChange={value => raw.value = value} /></div>
      {raw.value ? <JsonSyntax value={props.record} /> : props.format === 'instruction' ? <>
        <TextValue label="指令" value={props.record.instruction} />
        <TextValue label="回答" value={props.record.output} />
      </> : <>
        <ToolReferences record={props.record} />
        {entries(props.record.messages).map((message, index) => <MessageView key={index} message={asSample(message)} index={index} />)}
      </>}
    </div>;
  },
});

type ArgumentDraft = { text: string; invalid: boolean };

export const RecordEditor = defineComponent({
  props: {
    ...recordProps,
    toolSource: Object as PropType<PageQuery>,
    loadToolReferences: Function as PropType<LoadToolReferences>,
    useAllTools: Boolean,
    onChange: { type: Function as PropType<Change>, required: true },
  },
  setup(props) {
    const drafts = ref<(ArgumentDraft | undefined)[][]>([]);
    const loadReferences = props.loadToolReferences;
    const loadOptions: Loader<Choice> | undefined = loadReferences && ((request, signal) =>
      loadReferences(request, signal, toolReferenceNames(props.record)));
    const valid = () => !drafts.value.some(row => row?.some(draft => draft?.invalid));
    const messages = computed(() => entries(props.record.messages));
    const updateMessages = (next: Sample[]) => props.onChange({ ...props.record, messages: next }, valid());
    const updateMessage = (index: number, update: (message: Sample) => Sample) =>
      updateMessages(messages.value.map((message, position) => position === index ? update(asSample(message)) : message));
    const updateCalls = (messageIndex: number, nextCalls: Sample[]) => updateMessage(messageIndex, message => {
      const next = { ...message };
      if (nextCalls.length) next.tool_calls = nextCalls;
      else delete next.tool_calls;
      return next;
    });
    const updateArgument = (messageIndex: number, callIndex: number, text: string, apply: (value: Sample) => void) => {
      let parsed: unknown;
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = undefined;
      }
      const invalid = !parsed || typeof parsed !== 'object' || Array.isArray(parsed);
      const row = drafts.value[messageIndex] ?? (drafts.value[messageIndex] = []);
      row[callIndex] = { text, invalid };
      if (invalid) props.onChange(props.record, false);
      else apply(parsed as Sample);
    };

    return () => props.format === 'instruction' ? <div class="sample-stack">
      {([{ key: 'instruction', label: '指令', rows: 4 }, { key: 'output', label: '回答', rows: 6 }]).map(field =>
        <FInput key={field.key} name={field.key} label={field.label} type="textarea" minRows={field.rows}
          autocomplete="off" modelValue={String(props.record[field.key] ?? '')}
          onUpdate:modelValue={value => props.onChange({ ...props.record, [field.key]: value }, true)} />)}
    </div> : <div class="sample-stack">
      {!props.useAllTools && <ToolReferences record={props.record} source={props.toolSource} loader={loadOptions}
        onChange={references => props.onChange({ ...props.record, tool_refs: references }, valid())} />}
      <div class="row sample-head sample-list-head">
        <strong>消息</strong>
        <FButton variant="secondary" type="button" onClick={() => updateMessages([...messages.value, { role: 'assistant', content: '' }])}>添加消息</FButton>
      </div>
      {messages.value.map((rawMessage, index) => {
        const message = asSample(rawMessage);
        const calls = entries(message.tool_calls);
        const role = String(message.role || 'user');
        return <section key={index} class="sample-box sample-message" data-role={role}>
          <div class="row sample-head">
            <div role="group" aria-label={`修改消息 ${index + 1} 角色`}>
              <FDropdown label={role} items={roles} onSelect={value => updateMessage(index, item => ({ ...item, role: value }))} />
            </div>
            <FButton variant="danger" size="sm" type="button" onClick={() => {
              drafts.value.splice(index, 1);
              updateMessages(messages.value.filter((_, position) => position !== index));
            }}>删除</FButton>
          </div>
          <div class="sample-body sample-stack">
            <FInput name={`message-${index}-content`} label="消息内容" type="textarea" autoGrow minRows={2} maxRows={8}
              autocomplete="off" modelValue={typeof message.content === 'string' ? message.content : ''}
              onUpdate:modelValue={content => updateMessage(index, item => ({ ...item, content }))} />
            {calls.map((rawCall, callIndex) => {
              const call = asSample(rawCall);
              const fn = asSample(call.function);
              const draft = drafts.value[index]?.[callIndex];
              const name = `message-${index}-call-${callIndex}`;
              const changeFunction = (updated: Sample) => updateCalls(index,
                calls.map((entry, position) => position === callIndex ? { ...call, function: { ...fn, ...updated } } : entry));
              return <section key={callIndex} class="sample-box sample-call">
                <div class="row sample-head">
                  <FInput name={`${name}-name`} class="grow" label="工具调用名称" autocomplete="off" spellcheck={false}
                    modelValue={String(fn.name ?? '')} onUpdate:modelValue={value => changeFunction({ name: value })} />
                  <FButton variant="danger" size="sm" type="button" onClick={() => {
                    drafts.value[index]?.splice(callIndex, 1);
                    updateCalls(index, calls.filter((_, position) => position !== callIndex));
                  }}>删除</FButton>
                </div>
                <div class="sample-body sample-arguments">
                  <FInput name={`${name}-arguments`} label="工具参数（JSON 对象）" type="textarea" minRows={4}
                    autocomplete="off" spellcheck={false} error={draft?.invalid ? '请输入有效的 JSON 对象' : undefined}
                    modelValue={draft?.text ?? JSON.stringify(fn.arguments ?? {}, null, 2)}
                    onUpdate:modelValue={value => updateArgument(index, callIndex, value, args => changeFunction({ arguments: args }))} />
                </div>
              </section>;
            })}
            {role === 'assistant' && <div>
              <FButton variant="secondary" size="sm" type="button" onClick={() => updateCalls(index, [...calls, {
                id: `call_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`,
                type: 'function',
                function: { name: '', arguments: {} },
              }])}>添加工具调用</FButton>
            </div>}
          </div>
        </section>;
      })}
    </div>;
  },
});
