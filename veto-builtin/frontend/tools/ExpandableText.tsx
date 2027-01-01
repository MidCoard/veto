import { Vue, component, Button } from './runtime';
import { useI18n } from './runtime';

// Give keyboard users a target for scrolling bounded output without scrolling the conversation.
export function previewRegion() {
  const { t } = useI18n();
  return { tabindex: 0, role: 'group', 'aria-label': t('tool.contentPreview') };
}

export const TEXT_PREVIEW_CHARACTERS = 32 * 1024;

/** Keep full text available while bounding text, highlighting and line DOM until expanded. */
export const ExpandableText = component(
  (props: { text: string; className?: string; embedded?: boolean; render?: (visible: string) => import('vue').VNodeChild }) => {
    const limitState = Vue.shallowRef(TEXT_PREVIEW_CHARACTERS);
    return () => {
      const {
        text,
        className = 'text-xs font-mono text-dim whitespace-pre-wrap break-words bg-panel border border-rule rounded-lg p-2 max-h-64 overflow-y-auto',
        render,
      } = props;

      const { t } = useI18n();
      const limit = limitState.value;
      let end = Math.min(limit, text.length);
      const last = text.charCodeAt(end - 1);
      if (end < text.length && last >= 0xd800 && last <= 0xdbff) end -= 1;
      const visible = text.slice(0, end);
      return (
        <div class="min-w-0 space-y-2">
          {render?.(visible) ?? <pre {...(props.embedded ? {} : previewRegion())} class={className}>{visible}</pre>}
          {end < text.length && (
            <Button
              size="sm"
              variant="secondary"
              class="cursor-pointer rounded border border-rule px-3 py-1 text-xs text-dim hover:text-paper focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
              onClick={() => (limitState.value = limitState.value + TEXT_PREVIEW_CHARACTERS)}
            >
              {t('tool.showMoreResult', { count: text.length - end })}
            </Button>
          )}
        </div>
      );
    };
  },
  { name: 'ExpandableText', props: ['text', 'className', 'embedded', 'render'], inheritAttrs: false },
);
