const strings = {
  en: {
    title: 'Input needed',
    waiting: 'The agent is waiting for your choice.',
    other: 'Other',
    answer: 'Answer: ',
    placeholder: 'Enter your answer',
    tooLong: 'Answer must be 500 characters or fewer.',
    limit: 'Up to 500 characters.',
    sending: 'Sending…',
    continue: 'Continue',
    cancel: 'Cancel',
    error: 'Unable to reach the backend.',
    retry: 'Retry',
    recommended: '(Recommended)',
    offline: 'Connection lost. Answers are saved here; reconnect to submit.',
    loading: 'Loading questions…',
  },
  zh: {
    title: '需要你的回答',
    waiting: 'Agent 正在等待你的选择。',
    other: '其他',
    answer: '回答：',
    placeholder: '请输入你的回答',
    tooLong: '回答不能超过 500 个字符。',
    limit: '最多 500 个字符。',
    sending: '正在发送…',
    continue: '继续',
    cancel: '取消',
    error: '无法连接后端。',
    retry: '重试',
    recommended: '（推荐）',
    offline: '连接已断开。已保留当前回答，请重新连接后提交。',
    loading: '正在加载问题…',
  },
};
const css = `.veto-questions{color:rgb(var(--paper));font-size:14px;min-width:0}.veto-questions section{border:1px solid rgb(var(--accent)/.35);background:rgb(var(--panel));border-radius:12px;margin:12px 0;overflow:hidden}.veto-questions header{padding:12px 16px;border-bottom:1px solid rgb(var(--rule));background:rgb(var(--accent)/.05)}.veto-questions h3{font-size:12px;color:rgb(var(--accent));font-weight:600}.veto-questions p{margin:4px 0;white-space:pre-wrap;overflow-wrap:anywhere}.veto-questions .q-body{padding:16px;display:grid;gap:20px}.veto-questions fieldset{min-width:0;border:0;padding:0}.veto-questions legend{width:100%;font-size:14px;margin-bottom:8px}.veto-questions small{display:block;color:rgb(var(--dim));font-size:11px}
.veto-questions .q-options{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,13rem),1fr));gap:8px}
.veto-questions .q-options button{display:block;min-width:0;text-align:start;white-space:normal;overflow-wrap:anywhere;min-height:40px}
.veto-questions .q-options small{margin-top:2px;font-size:12px;font-weight:400}
.veto-questions .q-options button[aria-pressed=true]{border-color:rgb(var(--accent));background:rgb(var(--accent)/.1);box-shadow:inset 3px 0 rgb(var(--accent))}
.veto-questions .q-options + div{margin-top:10px}
.veto-questions footer{display:flex;gap:8px;align-items:center;flex-wrap:wrap;border-top:1px solid rgb(var(--rule));padding-top:12px}.veto-questions [role=alert]{color:rgb(var(--verdict));font-size:12px}.veto-questions .q-status{color:rgb(var(--dim));font-size:12px}`;
export function activate(host) {
  const {
    Vue: { h, defineComponent, nextTick, shallowRef },
    useSubscription,
  } = host;
  const OTHER = Symbol('other');
  const Card = defineComponent(
    (_, { attrs }) => {
      const choicesState = shallowRef({});
      const otherState = shallowRef({});
      const requestState = shallowRef(null);
      const errorState = shallowRef(null);
      const customInputs = new Map();
      const trackConnection = useSubscription();
      return () => {
        const { batch, context, invoke } = attrs;

        const t = strings[context.locale.startsWith('zh') ? 'zh' : 'en'];
        const choices = choicesState.value;
        const other = otherState.value;

        const submitting = requestState.value !== null;
        const error = errorState.value;

        trackConnection(() => () => {
          const request = requestState.value;
          requestState.value = null;
          request?.abort();
        }, [context.connected, context.invoke, context.subscribeRecovery, context.subscribeAction]);
        const answers = {};
        for (const question of batch.questions) {
          const choice = choices[question.id];
          if (choice === OTHER) answers[question.id] = (other[question.id] ?? '').trim();
          else if (choice !== undefined) answers[question.id] = choice;
        }
        const complete =
          batch.questions.length > 0 &&
          batch.questions.every((q) => answers[q.id] && Array.from(answers[q.id]).length <= 500);
        async function run(action) {
          if (requestState.value || !context.connected || (action === 'answer' && !complete)) return;
          const request = new AbortController();
          requestState.value = request;
          errorState.value = null;
          try {
            await invoke(
              action,
              { callId: batch.callId, ...(action === 'answer' ? { answers } : {}) },
              request.signal,
            );
          } catch (caught) {
            if (requestState.value === request) {
              errorState.value = { message: caught?.name === 'ApiError' ? caught.message : null };
            }
          } finally {
            if (requestState.value === request) requestState.value = null;
          }
        }
        return h(
          'section',
          null,
          h('header', null, h('h3', null, t.title), h('p', null, t.waiting)),
          h(
            'div',
            { class: 'q-body' },
            batch.questions.map((question) =>
              h(
                'fieldset',
                { key: question.id, disabled: submitting || !context.connected },
                h('legend', null, h('small', null, question.header), h('p', null, question.question)),
                h(
                  'div',
                  { class: 'q-options' },
                  question.options.map((option, index) =>
                    h(
                      host.components.Button,
                      {
                        variant: 'secondary', size: 'sm', type: 'button',
                        key: option.label,
                        'aria-pressed': choices[question.id] === option.label,
                        onClick: () =>
                          (choicesState.value = ((previous) => ({ ...previous, [question.id]: option.label }))(
                            choicesState.value,
                          )),
                      },
                      () => [
                        option.label.replace(/\s*\(Recommended\)\s*$/i, '').trim(),
                        index === 0 ? ` ${t.recommended}` : '',
                        h('small', null, option.description),
                      ],
                    ),
                  ),
                  h(
                    host.components.Button,
                    {
                      variant: 'secondary', size: 'sm', type: 'button',
                      'aria-pressed': choices[question.id] === OTHER,
                      onClick: async () => {
                        choicesState.value = { ...choicesState.value, [question.id]: OTHER };
                        await nextTick();
                        customInputs.get(question.id)?.focus();
                      },
                    },
                    () => t.other,
                  ),
                ),
                choices[question.id] === OTHER &&
                  h(
                    host.Vue.Fragment,
                    null,
                    h(host.components.Input, {
                      ref: (input) => {
                        if (input) customInputs.set(question.id, input);
                        else customInputs.delete(question.id);
                      },
                      autocomplete: 'off',
                      name: question.id,
                      'aria-label': t.answer + question.question,
                      'aria-invalid': Array.from(answers[question.id] ?? '').length > 500,
                      'aria-describedby': `q-limit-${batch.callId}-${question.id}`,
                      modelValue: other[question.id] ?? '',
                      'onUpdate:modelValue': (value) => {
                        otherState.value = { ...otherState.value, [question.id]: value };
                      },
                      placeholder: t.placeholder,
                    }),
                    h(
                      'p',
                      { class: 'q-status', id: `q-limit-${batch.callId}-${question.id}`, 'aria-live': 'polite' },
                      Array.from(answers[question.id] ?? '').length > 500 ? t.tooLong : t.limit,
                    ),
                  ),
              ),
            ),
            h(
              'footer',
              null,
              h(
                host.components.Button,
                {
                  variant: 'primary', size: 'sm', type: 'button',
                  disabled: !complete || submitting || !context.connected,
                  onClick: () => void run('answer'),
                },
                () => (submitting ? t.sending : t.continue),
              ),
              h(
                host.components.Button,
                { variant: 'secondary', size: 'sm', type: 'button', disabled: submitting || !context.connected, onClick: () => void run('cancel') },
                () => t.cancel,
              ),
              error && h('span', { role: 'alert' }, error.message ?? t.error),
            ),
          ),
        );
      };
    },
    { name: 'Card', inheritAttrs: false },
  );
  const Panel = defineComponent(
    (_, { attrs }) => {
      const snapshotState = shallowRef({ identity: null, items: [] });
      const errorState = shallowRef(false);
      const loadingState = shallowRef(true);
      const current = { current: { revision: -1 } };
      const reload = { current: undefined };
      const subscribe1 = useSubscription();
      return () => {
        const { context } = attrs;

        const t = strings[context.locale.startsWith('zh') ? 'zh' : 'en'];
        const identity = `${context.session}/${context.agent}`;
        const snapshot = snapshotState.value;
        const error = errorState.value;
        const loading = loadingState.value;

        function receive(data, connection) {
          if (
            connection !== current.current ||
            data.agentId !== context.agent ||
            data.revision < connection.revision
          )
            return;
          connection.revision = data.revision;
          snapshotState.value = { identity, items: data.items };
          errorState.value = false;
          loadingState.value = false;
        }
        async function invoke(action, arguments_, signal) {
          const connection = current.current;
          const data = await context.invoke(action, arguments_, signal);
          if (!signal.aborted) receive(data, connection);
        }
        subscribe1(() => {
          const connection = { revision: -1 };
          current.current = connection;
          errorState.value = false;
          loadingState.value = true;
          if (!context.connected) return;
          const controller = new AbortController();
          let generation = 0;
          const load = async () => {
            const request = ++generation;
            const revision = connection.revision;
            try {
              await invoke('list', {}, controller.signal);
            } catch {
              if (!controller.signal.aborted && request === generation && connection.revision === revision) {
                errorState.value = true;
                loadingState.value = false;
              }
            }
          };
          reload.current = load;
          const unsubscribe = context.subscribeAction('questions_changed', (data) => receive(data, connection));
          // The host calls resource subscriptions on focus/visibility recovery.
          const recover = context.subscribeRecovery(() => void load());
          void load();
          return () => {
            controller.abort();
            unsubscribe();
            recover();
            reload.current = undefined;
          };
        }, [identity, context.connected, context.invoke, context.subscribeRecovery, context.subscribeAction]);
        const items = snapshot.identity === identity ? snapshot.items : [];
        return h(
          'div',
          { class: 'veto-questions' },
          h('style', null, css),
          !context.connected && items.length > 0 && h('p', { class: 'q-status', role: 'status' }, t.offline),
          (loading || (!error && snapshot.identity !== identity)) && context.connected && h('p', { class: 'q-status', role: 'status' }, t.loading),
          error &&
            h(
              'p',
              { role: 'alert' },
              t.error,
              ' ',
              h(
                host.components.Button,
                { variant: 'secondary', size: 'sm', disabled: !context.connected, onClick: () => void reload.current?.() },
                () => t.retry,
              ),
            ),
          items.map((batch) =>
            h(Card, { key: `${identity}/${batch.callId}`, batch: batch, context: context, invoke }),
          ),
        );
      };
    },
    { name: 'Panel', inheritAttrs: false },
  );
  host.registerPanel('questions', 'conversation.footer', Panel);
}
