import { computed, defineComponent, h, type VNodeChild } from 'vue';
import type { RootContent } from 'hast';
import { unified } from 'unified';
import remarkParse from 'remark-parse';
import remarkGfm from 'remark-gfm';
import remarkRehype from 'remark-rehype';

const markdown = unified().use(remarkParse).use(remarkGfm).use(remarkRehype);

function safeHref(value: unknown) {
  if (typeof value !== 'string') return undefined;
  try {
    const { protocol } = new URL(value, document.baseURI);
    return ['http:', 'https:', 'mailto:'].includes(protocol) ? value : undefined;
  } catch {
    return undefined;
  }
}

function renderNode(node: RootContent): VNodeChild {
  if (node.type === 'text') return node.value;
  if (node.type !== 'element') return null;
  const { tagName, properties } = node;
  const children = node.children.map(renderNode);
  switch (tagName) {
    case 'a': {
      const href = safeHref(properties.href);
      return href ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <span>{children}</span>;
    }
    case 'img':
      return <span class="muted">[图片{properties.alt ? `：${String(properties.alt)}` : ''}]</span>;
    case 'input':
      return <input type="checkbox" checked={properties.checked === true} disabled aria-label="任务状态" />;
    case 'table':
      return <div class="sample-markdown-table"><table>{children}</table></div>;
    case 'ol':
      return <ol start={typeof properties.start === 'number' ? properties.start : undefined}>{children}</ol>;
    default:
      return h(tagName, { class: properties.className }, children);
  }
}

export default defineComponent({
  props: { content: { type: String, required: true } },
  setup(props) {
    const tree = computed(() => markdown.runSync(markdown.parse(props.content)));
    return () => <div class="sample-markdown">{tree.value.children.map(renderNode)}</div>;
  },
});
