import type { VNodeChild } from 'vue';

export function evaluationCode(content: VNodeChild, label: string, source = false) {
  return <div class="evaluation-code-frame">
    <pre class={['evaluation-code', source && 'evaluation-source']} role="region"
      aria-label={label} tabindex={0} translate="no">{content}</pre>
  </div>;
}
