import { FButton } from '@focess/ui';
import TrainerDisclosure from './TrainerDisclosure';
import { defineComponent, ref, type PropType } from 'vue';
import { evaluationCode } from './EvaluationCode';
import type { NativeMessage, ReferenceOutput } from './evaluationApi';

function functionCall(call: unknown) {
  if (!call || typeof call !== 'object' || !('function' in call)) return null;
  const fn = call.function;
  if (!fn || typeof fn !== 'object' || !('name' in fn) || typeof fn.name !== 'string' || !('arguments' in fn)) return null;
  return {name: fn.name, arguments: fn.arguments};
}

function argumentText(value: unknown) {
  if (typeof value !== 'string') return JSON.stringify(value, null, 2);
  try {
    const parsed = JSON.parse(value);
    // Only reindent a lossless object. Duplicate keys and large integers must stay verbatim.
    if (parsed && typeof parsed === 'object' && JSON.stringify(parsed) === value) return JSON.stringify(parsed, null, 2);
  } catch {
    // A malformed argument string is evidence too.
  }
  return value;
}

const CallBatch = defineComponent({
  props: {
    calls: {type: Array as PropType<unknown[]>, required: true},
    label: {type: String, required: true},
    message: Object as PropType<NativeMessage>,
    speaker: String,
  },
  setup(props) {
    const raw = ref(false);
    return () => {
      const {calls, message, label, speaker} = props;
      const functions = calls.map(functionCall);
      const evidence = message ?? calls;
      if (functions.some(call => !call) || (message?.content != null && typeof message.content !== 'string')) {
        return evaluationCode(JSON.stringify(evidence, null, 2), label);
      }
      const action = raw.value ? '查看调用' : message ? '消息原文' : '调用原文';
      return <div class="evaluation-message">
        <div class="section-head">
          <span class="muted inline-facts">{speaker && <span translate="no">{speaker}</span>}
            <span class="fact-count">{calls.length.toLocaleString('zh-CN')} 次调用</span></span>
          <FButton variant="secondary" size="sm" aria-label={label + ' ' + action}
            onClick={() => { raw.value = !raw.value; }}>{action}</FButton>
        </div>
        {raw.value ? evaluationCode(JSON.stringify(evidence, null, 2), label) : <>
          {typeof message?.content === 'string' && message.content && evaluationCode(message.content, label)}
          {functions.map((call, index) => call && <div class="evaluation-function" key={index}>
            <strong translate="no">{call.name}</strong>
            {evaluationCode(argumentText(call.arguments), `${label} 调用 ${index + 1} 的参数`)}
          </div>)}
        </>}
      </div>;
    };
  },
});

function isTextMessage(message: NativeMessage) {
  return typeof message.content === 'string' && Object.keys(message).every(key =>
    key === 'role' || key === 'content' ||
    (key === 'tool_calls' && Array.isArray(message.tool_calls) && message.tool_calls.length === 0));
}

export function sameOutputMessage(reference: NativeMessage, response: NativeMessage | null | undefined) {
  if (reference.role !== 'assistant' || response?.role !== 'assistant') return false;
  if (isTextMessage(reference) && isTextMessage(response)) return reference.content === response.content;
  return JSON.stringify(reference) === JSON.stringify(response);
}

export function messageBody(message: NativeMessage, label: string, turn?: number) {
  const speaker = turn && message.role === 'assistant' ? `第 ${turn} 轮` : message.role ?? '未知角色';
  if (Array.isArray(message.tool_calls) && message.tool_calls.length) {
    return <CallBatch key={label} calls={message.tool_calls} message={message} label={label} speaker={speaker}/>;
  }
  if (!isTextMessage(message)) return evaluationCode(JSON.stringify(message, null, 2), label);
  return <div class="evaluation-message" key={label}>
    <span class="muted" translate="no">{speaker}</span>
    {message.content ? evaluationCode(String(message.content), label) :
      <span class="muted">{message.role === 'assistant' ? '空回复，无工具调用。' : '空字符串'}</span>}
  </div>;
}

function datasetMessages(messages: NativeMessage[] | null, prefix: string) {
  if (!messages?.length) return <p class="muted">没有可核验的参考消息。</p>;
  return messages.map((message, index) => {
    const body = messageBody(message, `${prefix} ${index + 1}`);
    return message.role === 'tool' ? <TrainerDisclosure key={index} summary="参考对话中的工具回执">{body}</TrainerDisclosure> : body;
  });
}

export function sameTextTarget(output: ReferenceOutput & {expectedValues: string[] | null}) {
  const messages = output.targetMessages;
  return !output.referenceCalls && !output.referenceError && messages?.length === 1 &&
    messages[0].role === 'assistant' && isTextMessage(messages[0]) && output.expectedValues?.length === 1 &&
    messages[0].content === output.expectedValues[0];
}

export function referenceTitle(output: ReferenceOutput) {
  return output.referenceCalls || output.referenceError ? '方案参考输出' : '数据集参考输出';
}

export function referenceBody(output: ReferenceOutput) {
  if (output.referenceError) return <p class="muted">{output.referenceError}</p>;
  if (!output.referenceCalls) return datasetMessages(output.targetMessages, '参考消息');
  if (!output.referenceCalls.length) return <p class="muted">无需调用工具。</p>;
  return <CallBatch calls={output.referenceCalls} label="参考调用"/>;
}

export function originalTargets(output: ReferenceOutput) {
  const note = output.targetMessages && output.targetsReconstructed &&
    <small class="muted">按报告中的数据集版本和摘要还原</small>;
  if (!output.referenceCalls && !output.referenceError) return note;
  const names = (calls: unknown[]) => new Set(calls.map(call => functionCall(call)?.name).filter(Boolean));
  const original = names(output.targetMessages?.flatMap(message =>
    Array.isArray(message.tool_calls) ? message.tool_calls : []) ?? []);
  const reference = names(output.referenceCalls ?? []);
  const differentTools = original.size > 0 && reference.size > 0 &&
    (original.size !== reference.size || [...original].some(name => !reference.has(name)));
  return <TrainerDisclosure summary="数据集原始标注">
    {note}
    {differentTools && <p class="muted">原标注与方案参考输出的工具名不同。方案参考工具为 <code translate="no">{[...reference].join('、')}</code>。</p>}
    {datasetMessages(output.targetMessages, '标注消息')}
  </TrainerDisclosure>;
}
