import type * as Vue from 'vue';

export type PluginComponent<P extends object> = Vue.FunctionalComponent<P> | Vue.DefineSetupFnComponent<P>;
export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
export interface FrontendModule { id: string; pluginId: string; apiVersion: number; source: string; tools?: Record<string, string> }
export interface PluginContext {
  session: string;
  agent: string;
  locale: string;
  connected: boolean;
  /** Available in host surfaces that support opening a session Agent. */
  openAgent?: (agentId: string) => Promise<void>;
  /** Live session event with a plugin-local topic (as passed to PluginHost.publish); not a turn outcome. */
  subscribeAction(topic: string, listener: (data: Record<string, Json>) => void): () => void;
  /** Refresh feature-owned state after the host regains focus/visibility; not a live data event. */
  subscribeRecovery(listener: () => void): () => void;
  /** Requests are also cancelled when the session's frontend plugin is disposed. */
  invoke<T extends Json = Json>(action: string, arguments_: Record<string, Json>, signal?: AbortSignal): Promise<T>;
}
export interface ReferenceProps { reference: string; context: PluginContext }
export interface PanelProps { context: PluginContext; onCount?: (count: number | null) => void }
export interface ToolIdentity { toolName?: string; pluginId?: string; localId?: string }
export interface ToolPresentationProps extends ToolIdentity {
  context: PluginContext;
  args?: Record<string, unknown>;
  text?: string;
  success?: boolean;
  result?: { text: string; success?: boolean };
}
export interface ToolRenderer {
  call?: PluginComponent<ToolPresentationProps>;
  result?: PluginComponent<ToolPresentationProps>;
  conversation?: PluginComponent<ToolPresentationProps>;
  headerTarget?: (args: Record<string, unknown>) => string | undefined;
}
export interface FrontendHost {
  apiVersion: 2;
  /** Bind one subscription to mounted DOM, replacing it when its inputs change. */
  useSubscription(): (start: () => void | (() => void), inputs: readonly unknown[]) => void;
  Vue: typeof Vue;
  signal: AbortSignal;
  components: {
    Input: Vue.Component<{ modelValue: string; 'onUpdate:modelValue'?: (value: string) => void }>;
    Disclosure: Vue.Component<{ summary?: string; summaryAttrs?: Vue.HTMLAttributes }>;
    Button: Vue.Component<Vue.ButtonHTMLAttributes & {
      variant?: 'primary' | 'secondary' | 'ghost' | 'danger';
      size?: 'sm' | 'md' | 'lg';
      loading?: boolean;
    }>;
    CodeBlock: PluginComponent<{ code: string; language?: string; className?: string; showLineNumbers?: boolean }>;
    Markdown: PluginComponent<{ content: string; className?: string; isStreaming?: boolean }>;
  };
  registerToolRenderer(localToolId: string, renderer: ToolRenderer): void;
  registerInspector(id: string, labels: Record<string, string>, component: PluginComponent<PanelProps>): void;
  registerReferenceRenderer(tokenType: string, component: PluginComponent<ReferenceProps>): void;
  registerPanel(id: string, slot: 'conversation.footer', component: PluginComponent<PanelProps>): void;
}
/** Plugins compile TS/JSX to self-contained ESM, obtaining the host's Vue instance here. */
export interface FrontendPlugin { activate(host: FrontendHost): void | (() => void) }
