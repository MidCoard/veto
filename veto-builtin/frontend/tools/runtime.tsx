import type { InjectionKey, Ref } from 'vue';
import type { FrontendHost } from '../../../veto-api/frontend';
import { en, zh } from './translations';
export let Vue: FrontendHost['Vue'];
let host: FrontendHost;
export let Disclosure: FrontendHost['components']['Disclosure'];
export let Button: FrontendHost['components']['Button'];
const localeKey: InjectionKey<Ref<string>> = Symbol('tool locale');
export type Translate = (key: string, values?: Record<string, string | number>) => string;
export function configure(value: FrontendHost) {
  host = value;
  Button = value.components.Button;
  Disclosure = value.components.Disclosure;
  Vue = value.Vue;
}

// Modules are evaluated before activate supplies Vue. Component options can be declared eagerly.
export function component<P extends object>(
  setup: (props: P, context: import('vue').SetupContext) => () => import('vue').VNodeChild,
  options: { name: string; props: (keyof P)[]; inheritAttrs: boolean },
) {
  return { ...options, setup } as unknown as import('vue').DefineComponent<P>;
}
export const LocaleScope = component(
  (props: { locale: string }, { slots }) => {
    Vue.provide(
      localeKey,
      Vue.computed(() => props.locale),
    );
    return () => slots.default?.();
  },
  { name: 'LocaleScope', props: ['locale'], inheritAttrs: false },
);

export function useI18n() {
  const lang = Vue.inject(localeKey)?.value ?? 'en';
  const dictionary = lang.startsWith('zh') ? zh : en;
  const t: Translate = (key, values = {}) =>
    (dictionary[key] ?? en[key] ?? key).replace(/\{(\w+)\}/g, (_match: string, name: string) =>
      String(values[name] ?? `{${name}}`),
    );
  return { t, lang };
}
export function CodeHighlight(props: {
  code: string;
  language?: string;
  className?: string;
  showLineNumbers?: boolean;
}) {
  return <host.components.CodeBlock {...props} />;
}
export function StreamingMarkdown(props: { content: string; isStreaming?: boolean; className?: string }) {
  return <host.components.Markdown {...props} />;
}
