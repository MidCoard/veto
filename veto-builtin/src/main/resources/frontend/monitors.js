// Builtin owns monitor presentation, translations, reads, controls and cleanup.
export function activate(host) {
  const {
    Vue: { h, defineComponent, shallowRef, nextTick },
    useSubscription,
  } = host;
  const words = {
    en: {
      title: 'Monitors',
      empty: 'No monitors in this session.',
      loading: 'Loading monitors…',
      error: 'Could not refresh monitors.',
      stale: 'Waiting for connection',
      retry: 'Retry',
      pause: 'Pause',
      resume: 'Resume',
      cancel: 'Cancel',
      working: 'Updating…',
      details: 'Notifications',
      previous: 'Previous',
      next: 'Next',
      truncated: 'Read more',
      hint: 'Controls affect future delivery; they do not stop work already running.',
      group: 'Group task outcomes',
    },
    zh: {
      title: '监控',
      empty: '此会话暂无监控。',
      loading: '正在加载监控…',
      error: '无法刷新监控。',
      stale: '等待连接',
      retry: '重试',
      pause: '暂停',
      resume: '恢复',
      cancel: '取消',
      working: '正在更新…',
      details: '通知记录',
      previous: '上一页',
      next: '下一页',
      truncated: '继续阅读',
      hint: '操作影响后续投递，不会停止已经运行的工作。',
      group: '协作任务结果',
    },
  };
  const labels = {
    en: {
      interrupted: 'Source needs recovery',
      title: 'Monitors',
      cancelled: 'Cancelled',
      paused: 'Paused',
      pending: 'Awaiting delivery',
      triggered: 'Triggered',
      'activation.APPENDED': 'Added to context · Awaiting processing',
      'activation.RUNNING': 'Agent processing',
      'activation.COMPLETED': 'Agent processing completed',
      'activation.FAILED': 'Agent processing failed',
      'activation.CANCELLED': 'Request cancelled · No automatic processing',
      'activation.INTERRUPTED': 'Processing interrupted · Outcome unknown',
      'activation.UNKNOWN': 'Added to context · Processing state unknown',
      'activation.interruptedHint':
        'No task was replayed. Check the original task before deciding what to do next.',
      delivered: 'Added to Agent context',
      active: 'Watching',
      error: 'Could not load Monitors',
      empty: 'No Monitors in this session',
      time: 'Scheduled wake-up',
      group: 'Group events',
      groupPurpose: 'Receive collaborator outcomes',
      pause: 'Pause reminder',
      resume: 'Resume reminder',
      cancel: 'Cancel reminder',
      confirmCancel: 'Confirm cancellation',
      cancelPrompt: 'Cancel this reminder?',
      keep: 'Keep reminder',
      updating: 'Updating…',
      controlHint:
        'These controls affect pending reminders. They do not stop Agent or tool execution already in progress.',
      controlError: 'Could not update this reminder. Its state is unconfirmed; refresh before trying again.',
      details: 'Details',
    },
    zh: {
      interrupted: '监测来源待恢复',
      title: '监测与提醒',
      cancelled: '已取消',
      paused: '已暂停',
      pending: '待交付',
      triggered: '已触发',
      'activation.APPENDED': '已加入上下文 · 待处理',
      'activation.RUNNING': 'Agent 处理中',
      'activation.COMPLETED': 'Agent 处理已完成',
      'activation.FAILED': 'Agent 处理失败',
      'activation.CANCELLED': '请求已取消 · 不再自动处理',
      'activation.INTERRUPTED': '处理已中断 · 结果未知',
      'activation.UNKNOWN': '已加入上下文 · 处理状态未知',
      'activation.interruptedHint': '未重放任务。请先核查原任务，再决定下一步。',
      delivered: '已加入 Agent 上下文',
      active: '监测中',
      error: '无法加载监测记录',
      empty: '此会话暂无监测或提醒',
      time: '定时唤醒',
      group: '团队事件',
      groupPurpose: '接收协作者的执行结果',
      pause: '暂停提醒',
      resume: '恢复提醒',
      cancel: '取消提醒',
      confirmCancel: '确认取消',
      cancelPrompt: '取消此提醒？',
      keep: '保留提醒',
      updating: '正在更新…',
      controlHint: '这些操作只影响待处理提醒，不会停止已开始的 Agent 或工具执行。',
      controlError: '无法更新提醒，状态尚未确认；请刷新后再尝试。',
      details: '详情',
    },
  };
  const button =
    'ui-button rounded border border-rule px-2 py-1.5 hover:bg-paper/5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-paper disabled:opacity-50';
  const canControl = (item) =>
    item?.kind === 'TIME_ONCE' &&
    (['ACTIVE', 'PAUSED'].includes(item.state) || (item.state === 'COMPLETED' && item.controllable));
  const Panel = defineComponent(
    (_, { attrs }) => {
      const pageState = shallowRef(0);
      const dataState = shallowRef(null);
      const failedState = shallowRef(false);
      const revisionState = shallowRef(0);
      const workingState = shallowRef(null);
      const controlErrorState = shallowRef(false);
      const loadingState = shallowRef(true);
      const confirmationState = shallowRef(null);
      const write = { current: null };
      const snapshot = { current: null };
      const subscribe1 = useSubscription();
      const refresh = () => {
        confirmationState.value = null;
        revisionState.value++;
      };
      const subscribe2 = useSubscription();
      const subscribe3 = useSubscription();
      const subscribe4 = useSubscription();
      const subscribe5 = useSubscription();
      return () => {
        const { context, onCount } = attrs;

        const locale = context.locale.startsWith('zh') ? 'zh' : 'en';
        const t = { ...words[locale], ...labels[locale] };
        const page = pageState.value;
        const data = dataState.value;
        const failed = failedState.value;
        const revision = revisionState.value;
        const working = workingState.value;
        const controlError = controlErrorState.value;
        const loading = loadingState.value;
        const confirmation = confirmationState.value;

        subscribe1(() => () => write.current?.abort(), []);

        subscribe2(() => context.subscribeRecovery(refresh), [context.subscribeRecovery, refresh]);
        subscribe3(() => {
          snapshot.current = null;
        }, [context.connected]);
        subscribe4(() => {
          confirmationState.value = null;
          if (!context.connected) return;
          const controller = new AbortController();
          // Retain only updates racing this controller read, then release them.
          const changes = new Map();
          let fetching = true;
          let latest = snapshot.current?.revision ?? -1;
          const receive = (value) => {
            if (!Number.isSafeInteger(value?.revision) || value.revision <= latest || !value.item?.id) return;
            latest = value.revision;
            const selected = confirmationState.value;
            if (selected?.id === value.item.id && (!canControl(value.item) || selected.state !== value.item.state))
              confirmationState.value = null;
            if (fetching) changes.set(value.item.id, value);
            const current = snapshot.current;
            if (current?.items.some((item) => item.id === value.item.id)) {
              const updated = {
                ...current,
                revision: value.revision,
                items: current.items.map((item) => (item.id === value.item.id ? value.item : item)),
              };
              snapshot.current = updated;
              dataState.value = updated;
            } else if (!fetching) refresh();
          };
          const unsubscribe = context.subscribeAction('monitor_changed', receive);
          failedState.value = false;
          loadingState.value = true;
          context
            .invoke('list', { offset: page * 20 }, controller.signal)
            .then((value) => {
              if (controller.signal.aborted) return;
              if (!Number.isSafeInteger(value.revision)) throw new Error('Invalid monitor snapshot');
              fetching = false;
              let unseen = false;
              const items = value.items.map((item) => {
                const change = changes.get(item.id);
                return change && change.revision > value.revision ? change.item : item;
              });
              for (const change of changes.values()) {
                if (change.revision > value.revision && !value.items.some((item) => item.id === change.item.id))
                  unseen = true;
              }
              latest = Math.max(latest, value.revision);
              const updated = { ...value, revision: latest, items };
              changes.clear();
              if (page > 0 && items.length === 0) {
                snapshot.current = null;
                pageState.value = 0;
                return;
              }
              snapshot.current = updated;
              dataState.value = updated;
              loadingState.value = false;
              if (unseen) refresh();
            })
            .catch(() => {
              if (!controller.signal.aborted) {
                fetching = false;
                changes.clear();
                failedState.value = true;
                loadingState.value = false;
              }
            });
          return () => {
            controller.abort();
            unsubscribe();
          };
        }, [context.invoke, context.subscribeAction, context.connected, page, revision, refresh]);
        subscribe5(() => {
          onCount?.(failed || !context.connected ? null : (data?.total ?? null));
        }, [data, failed, context.connected, onCount]);
        const control = async (id, action) => {
          if (write.current || !context.connected || loadingState.value || failedState.value) return;
          confirmationState.value = null;
          const controller = new AbortController();
          write.current = controller;
          workingState.value = id;
          controlErrorState.value = false;
          try {
            await context.invoke(action, { id }, controller.signal);
          } catch {
            if (!controller.signal.aborted && !host.signal.aborted) controlErrorState.value = true;
          } finally {
            if (!controller.signal.aborted && !host.signal.aborted) {
              write.current = null;
              loadingState.value = true;
              workingState.value = null;
              refresh();
            }
          }
        };
        const unavailable = !context.connected || failed || loading;
        function dismissConfirmation() {
          const trigger = confirmationState.value?.trigger;
          confirmationState.value = null;
          trigger?.focus();
        }
        return h(
          'div',
          { class: 'min-h-full p-3 space-y-2' },
          !context.connected && h('p', { role: 'status', class: 'text-xs text-dim' }, t.stale),
          (failed || controlError) &&
            h(
              'p',
              { role: 'alert', class: 'text-xs text-verdict' },
              controlError ? t.controlError : t.error,
              ' ',
              h(
                host.components.Button,
                { variant: 'secondary', size: 'sm', class: button, onClick: refresh, disabled: !context.connected },
                () => t.retry,
              ),
            ),
          !data &&
            !failed &&
            context.connected &&
            h('p', { role: 'status', class: 'text-xs text-dim' }, t.loading),
          data?.total === 0 && !unavailable && h('p', { class: 'text-xs text-dim' }, t.empty),
          ...(data?.items ?? []).map((item) =>
            h(
              'article',
              { key: item.id, class: 'rounded-xl border border-rule bg-ink/40 p-3 text-xs' },
              h(
                'div',
                { class: 'flex flex-wrap justify-between gap-2 text-dim' },
                h(
                  'span',
                  null,
                  item.kind === 'TIME_ONCE'
                    ? t.time
                    : item.kind === 'RESOURCE_EVENT'
                      ? t.group
                      : context.locale.startsWith('zh')
                        ? '后台任务'
                        : 'Background tasks',
                ),
                h(
                  'span',
                  null,
                  item.state === 'INTERRUPTED'
                    ? t.interrupted
                    : item.state === 'CANCELLED'
                      ? t.cancelled
                      : item.state === 'PAUSED'
                        ? t.paused
                        : item.pending > 0
                          ? t.pending
                          : item.state === 'COMPLETED'
                            ? t.triggered
                            : t.active,
                ),
              ),
              h(
                'div',
                { class: 'mt-2 text-paper whitespace-pre-wrap break-words' },
                item.kind === 'RESOURCE_EVENT'
                  ? t.group
                  : h(Content, {
                      key: JSON.stringify([item.purpose, item.purposeTruncated]),
                      context,
                      item,
                      event: { content: item.purpose, truncated: item.purposeTruncated },
                      t,
                      action: 'purpose',
                    }),
              ),
              item.dueAt &&
                h(
                  'time',
                  { class: 'mt-2 block text-dim', dateTime: item.dueAt },
                  new Date(item.dueAt).toLocaleString(context.locale),
                ),
              canControl(item) &&
                h(
                  'div',
                  { class: 'mt-3 space-y-2' },
                  h(
                    'div',
                    { class: 'flex flex-wrap gap-2' },
                    h(
                      host.components.Button,
                      {
                        variant: 'secondary', size: 'sm',
                        class: button,
                        disabled: !!working || unavailable,
                        onClick: () => control(item.id, item.state === 'PAUSED' ? 'resume' : 'pause'),
                      },
                      () => item.state === 'PAUSED' ? t.resume : t.pause,
                    ),
                    h(
                      host.components.Button,
                      {
                        variant: 'secondary', size: 'sm',
                        class: button,
                        disabled: !!working || unavailable,
                        'aria-expanded': confirmation?.id === item.id,
                        onClick: (event) => {
                          if (write.current || loadingState.value || failedState.value) return;
                          const trigger = event.currentTarget;
                          confirmationState.value = { id: item.id, state: item.state, trigger };
                          void nextTick(() => trigger.parentElement?.querySelector('[data-keep-reminder]')?.focus());
                        },
                      },
                      () => t.cancel,
                    ),
                    confirmation?.id === item.id &&
                      h(
                        'div',
                        {
                          role: 'group',
                          'aria-label': t.cancelPrompt,
                          class: 'flex w-full flex-wrap items-center gap-2',
                          onKeydown: (event) => {
                            if (event.key === 'Escape') {
                              event.stopPropagation();
                              dismissConfirmation();
                            }
                          },
                        },
                        h('span', null, t.cancelPrompt),
                        h(
                          host.components.Button,
                          { variant: 'secondary', size: 'sm', 'data-keep-reminder': '', onClick: dismissConfirmation },
                          () => t.keep,
                        ),
                        h(
                          host.components.Button,
                          {
                            variant: 'secondary',
                            size: 'sm',
                            disabled: !!working || unavailable,
                            onClick: () => {
                              const selected = confirmationState.value;
                              const current = snapshot.current?.items.find((row) => row.id === item.id);
                              if (selected?.id !== item.id || !canControl(current) || selected.state !== current.state)
                                return;
                              dismissConfirmation();
                              void control(item.id, 'cancel');
                            },
                          },
                          () => t.confirmCancel,
                        ),
                      ),
                  ),
                  h('p', { class: 'text-dim' }, working === item.id ? t.working : t.hint),
                ),
              h(Details, { context, item, t, revision }),
            ),
          ),
          data &&
            data.total > 20 &&
            h(
              'nav',
              { class: 'flex items-center justify-between gap-2', 'aria-label': t.title },
              h(
                host.components.Button,
                {
                  variant: 'secondary', size: 'sm',
                  class: button,
                  disabled: page === 0,
                  onClick: () => {
                    snapshot.current = null;
                    dataState.value = null;
                    pageState.value = page - 1;
                  },
                },
                () => t.previous,
              ),
              h('span', null, page + 1, ' / ', Math.ceil(data.total / 20)),
              h(
                host.components.Button,
                {
                  variant: 'secondary', size: 'sm',
                  class: button,
                  disabled: (page + 1) * 20 >= data.total,
                  onClick: () => {
                    snapshot.current = null;
                    dataState.value = null;
                    pageState.value = page + 1;
                  },
                },
                () => t.next,
              ),
            ),
        );
      };
    },
    { name: 'Panel', inheritAttrs: false },
  );
  const Details = defineComponent(
    (_, { attrs }) => {
      const openState = shallowRef(false);
      const pageState = shallowRef(0);
      const dataState = shallowRef(null);
      const failedState = shallowRef(false);
      const subscribe1 = useSubscription();
      return () => {
        const { context, item, t, revision } = attrs;

        const open = openState.value;
        const page = pageState.value;
        const data = dataState.value;
        const failed = failedState.value;
        subscribe1(() => {
          if (!open || !context.connected) return;
          const controller = new AbortController();
          failedState.value = false;
          context
            .invoke('details', { id: item.id, offset: page * 10 }, controller.signal)
            .then((value) => {
              if (!controller.signal.aborted) dataState.value = value;
            })
            .catch(() => {
              if (!controller.signal.aborted) failedState.value = true;
            });
          return () => controller.abort();
        }, [open, page, context.invoke, context.connected, item, revision]);
        return h(
          host.components.Disclosure,
          { summary: t.details, class: 'mt-2 text-dim', onToggle: (event) => (openState.value = event.currentTarget.open) },
          () => [
            h('p', { class: 'mt-2 break-all' }, 'Agent: ', item.agentId),
            failed && h('p', { role: 'alert', class: 'text-verdict' }, t.error),
            open && !data && !failed && h('p', { role: 'status' }, t.loading),
            ...(data?.items ?? []).map((event) =>
              h(
                'div',
                { key: event.id, class: 'mt-2 whitespace-pre-wrap break-words' },
                h('p', null, t['activation.' + event.state] ?? t['activation.UNKNOWN']),
                event.state === 'INTERRUPTED' && h('p', null, t['activation.interruptedHint']),
                h(Content, { key: JSON.stringify([event.content, event.truncated]), context, item, event, t }),
              ),
            ),
            data &&
              data.total > 10 &&
              h(
                'div',
                { class: 'mt-2 flex gap-2' },
                h(
                  host.components.Button,
                  {
                    variant: 'secondary', size: 'sm',
                    class: button,
                    disabled: page === 0,
                    onClick: () => {
                      dataState.value = null;
                      pageState.value = page - 1;
                    },
                  },
                  () => t.previous,
                ),
                h(
                  host.components.Button,
                  {
                    variant: 'secondary', size: 'sm',
                    class: button,
                    disabled: (page + 1) * 10 >= data.total,
                    onClick: () => {
                      dataState.value = null;
                      pageState.value = page + 1;
                    },
                  },
                  () => t.next,
                ),
              ),
          ],
        );
      };
    },
    { name: 'Details', inheritAttrs: false },
  );
  const Content = defineComponent(
    (_, { attrs }) => {
      const contentState = shallowRef(attrs.event.content);
      const moreState = shallowRef(attrs.event.truncated);
      const busyState = shallowRef(false);
      const failedState = shallowRef(false);
      const request = { current: null };
      const subscribe1 = useSubscription();
      return () => {
        const { context, item, event, t, action = 'content' } = attrs;

        const content = contentState.value;
        const more = moreState.value;
        const busy = busyState.value;
        const failed = failedState.value;

        subscribe1(() => () => request.current?.abort(), []);
        const load = async () => {
          if (request.current || !context.connected) return;
          const controller = new AbortController();
          request.current = controller;
          busyState.value = true;
          failedState.value = false;
          try {
            const value = await context.invoke(
              action,
              { id: item.id, ...(event.id ? { eventId: event.id } : {}), offset: content.length },
              controller.signal,
            );
            if (!controller.signal.aborted) {
              contentState.value = content + value.content;
              moreState.value = content.length + value.content.length < value.total;
            }
          } catch {
            if (!controller.signal.aborted) failedState.value = true;
          } finally {
            if (!controller.signal.aborted) {
              request.current = null;
              busyState.value = false;
            }
          }
        };
        return h(
          'div',
          null,
          h('p', null, content),
          failed && h('p', { role: 'alert' }, t.error),
          more &&
            h(
              host.components.Button,
              { variant: 'secondary', size: 'sm', class: button, disabled: busy || !context.connected, onClick: load },
              () => busy ? t.loading : failed ? t.retry : t.truncated,
            ),
        );
      };
    },
    { name: 'Content', inheritAttrs: false },
  );
  host.registerInspector('monitors', { en: words.en.title, zh: words.zh.title }, Panel);
}
