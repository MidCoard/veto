import {createApp, type VNode} from 'vue';
export * from '@testing-library/dom';

const mounted = new Set<() => void>();

export function render(node: VNode) {
  const container = document.body.appendChild(document.createElement('div'));
  const app = createApp({render: () => node});
  app.mount(container);
  mounted.add(() => {app.unmount(); container.remove();});
  return {container};
}

export function cleanup() {
  for (const remove of mounted) remove();
  mounted.clear();
}
