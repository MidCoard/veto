// Delivered with builtin. The host knows only inspector and action contracts.
export function activate(host) {
  const {
    Vue: { h, defineComponent, shallowRef },
    useSubscription,
  } = host;
  const translations = {
    en: {
      title: 'Group tasks',
      loading: 'Loading…',
      error: 'Could not refresh group records.',
      retry: 'Retry',
      offline: 'Waiting for connection; showing saved records.',
      empty: 'No group tasks in this session.',
      previous: 'Previous',
      next: 'Next',
      more: 'Read more',
      brief: 'Task objective',
      tasks: 'Tasks',
      history: 'State history',
      description: 'Description',
      report: 'Report',
      mate: 'View Mate',
      dependencies: 'Dependencies',
      independent: 'None; independent',
      legacy: 'Recovered from legacy records; some transitions were not saved.',
      inactive: 'Execution is offline; showing the last saved state.',
      unknown: 'Not recorded',
      navigationError: 'This Agent could not be opened. Refresh and try again.',
      request: 'Request',
      dispatch: 'Dispatch',
      retries: 'Retries',
      completedHint: 'A received report is not independent verification.',
      states: {
        COMPLETED: 'Completed',
        VERIFIED: 'Report received',
        REPORTED: 'Report received',
        RUNNING: 'Running',
        PENDING: 'Waiting',
        FAILED: 'Failed',
        CANCEL_REQUESTED: 'Cancellation requested · awaiting stop confirmation',
        CANCELLED: 'Cancelled',
        STALE: 'Removed',
        DISBANDED: 'Disbanded',
        ACTIVE: 'Active',
        INTERRUPTED: 'Interrupted · not automatically replayed',
      },
    },
    zh: {
      title: '协作任务',
      loading: '正在加载…',
      error: '无法刷新协作记录。',
      retry: '重试',
      offline: '等待连接；当前显示已保存记录。',
      empty: '此会话暂无协作任务。',
      previous: '上一页',
      next: '下一页',
      more: '继续阅读',
      brief: '任务目标',
      tasks: '任务',
      history: '状态历史',
      description: '任务说明',
      report: '报告',
      mate: '查看 Mate',
      dependencies: '依赖',
      independent: '无，可独立执行',
      legacy: '从旧会话记录恢复；部分状态变化未保存。',
      inactive: '执行进程已结束；以下为最后保存的状态。',
      unknown: '状态未记录',
      navigationError: '无法打开此 Agent，请刷新后重试。',
      request: '请求',
      dispatch: '派发',
      retries: '重试次数',
      completedHint: '收到报告不代表结论已独立核验。',
      states: {
        COMPLETED: '已完成',
        VERIFIED: '已提交报告',
        REPORTED: '已提交报告',
        RUNNING: '执行中',
        PENDING: '等待依赖',
        FAILED: '失败',
        CANCEL_REQUESTED: '已请求取消 · 等待停止确认',
        CANCELLED: '已取消',
        STALE: '已移除',
        DISBANDED: '已解散',
        ACTIVE: '进行中',
        INTERRUPTED: '已中断 · 未自动重派',
      },
    },
  };
  const css = `.builtin-groups{padding:12px;color:rgb(var(--paper));font-size:12px;line-height:1.65;min-width:0}.builtin-groups *{box-sizing:border-box}.builtin-groups article,.builtin-groups section{border:1px solid rgb(var(--rule));border-radius:10px;padding:12px;margin:8px 0;min-width:0}.builtin-groups section{background:rgb(var(--panel))}.builtin-groups article{background:rgb(var(--ink)/.4)}.builtin-groups p{white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0}.builtin-groups header,.builtin-groups nav{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}.builtin-groups button{font:inherit;border:1px solid rgb(var(--rule));border-radius:6px;background:transparent;color:inherit;padding:5px 8px;cursor:pointer}.builtin-groups button:hover:not(:disabled){background:rgb(var(--paper)/.08)}.builtin-groups button:active:not(:disabled){background:rgb(var(--paper)/.14)}.builtin-groups button:disabled{opacity:.5;cursor:default}.builtin-groups button:focus-visible,.builtin-groups summary:focus-visible{outline:2px solid rgb(var(--accent));outline-offset:2px}.builtin-groups summary{cursor:pointer;padding:6px 0}.builtin-groups summary:hover{color:rgb(var(--accent))}.builtin-groups .bg-muted{color:rgb(var(--dim))}.builtin-groups [role=alert]{color:rgb(var(--verdict))}.builtin-groups code{font-family:inherit;overflow-wrap:anywhere}.builtin-groups details{margin-top:8px}.builtin-groups time{color:rgb(var(--dim))}`;
  const status = (t, value) => t.states[value] ?? t.unknown;
  const Disclosure = defineComponent(
    (_, { attrs, slots }) => {
      const openState = shallowRef(false);
      return () => {
        const { label } = attrs;
        const children = slots.default?.();

        const open = openState.value;
        return h(
          host.components.Disclosure,
          { summary: label, onToggle: (event) => (openState.value = event.currentTarget.open) },
          open && children,
        );
      };
    },
    { name: 'Disclosure', inheritAttrs: false },
  );
  const Page = defineComponent(
    (_, { attrs }) => {
      const pageState = shallowRef(0);
      const dataState = shallowRef(null);
      const failedState = shallowRef(false);
      const loadingState = shallowRef(true);
      const retryState = shallowRef(0);
      const current = { current: null };
      const latest = { current: -1 };
      const subscribe1 = useSubscription();
      const subscribe2 = useSubscription();
      const subscribe3 = useSubscription();
      return () => {
        const { context, action, args, t, revision, renderItem, onCount, empty = t.empty } = attrs;

        const page = pageState.value;
        const data = dataState.value;
        const failed = failedState.value;
        const loading = loadingState.value;
        const retry = retryState.value;

        const key = JSON.stringify(args);
        subscribe1(() => {
          latest.current = -1;
          if (!context.connected) return;
          return context.subscribeAction('group_changed', (update) => {
            const changed = update.group;
            if (!changed || !Number.isSafeInteger(update.revision) || update.revision <= latest.current) return;
            if (action !== 'list' && changed.id !== JSON.parse(key).groupId) return;
            if (action === 'changeNodes') return;
            latest.current = update.revision;
            const previous = current.current;
            const row = action === 'list' && previous?.items.find((item) => item.id === changed.id);
            if (row) {
              const value = {
                ...previous,
                revision: update.revision,
                totalNodeCount: previous.totalNodeCount + changed.nodeCount - row.nodeCount,
                items: previous.items.map((item) =>
                  item.id === changed.id ? { ...item, ...changed, changeCount: null } : item,
                ),
              };
              current.current = value;
              dataState.value = value;
              failedState.value = false;
              loadingState.value = false;
            } else {
              // Membership and open detail pages remain bounded reads owned by this plugin.
              retryState.value = retryState.value + 1;
            }
          });
        }, [context.subscribeAction, context.connected, action, key]);
        subscribe2(() => {
          if (!context.connected) return;
          const controller = new AbortController();
          loadingState.value = true;
          failedState.value = false;
          context
            .invoke(action, { ...JSON.parse(key), offset: page * 20, limit: 20 }, controller.signal)
            .then((value) => {
              if (controller.signal.aborted) return;
              if (value.revision < latest.current) {
                retryState.value = retryState.value + 1;
                return;
              }
              latest.current = value.revision;
              if (page > 0 && value.items.length === 0) {
                pageState.value = 0;
                current.current = null;
                dataState.value = null;
                return;
              }
              current.current = value;
              dataState.value = value;
              loadingState.value = false;
            })
            .catch(() => {
              if (!controller.signal.aborted) {
                failedState.value = true;
                loadingState.value = false;
              }
            });
          return () => controller.abort();
        }, [context.invoke, context.connected, action, key, page, revision, retry]);
        subscribe3(() => {
          onCount?.(
            !context.connected || failed || !data ? null : action === 'list' ? data.totalNodeCount : data.total,
          );
        }, [onCount, data, context.connected, failed, action]);
        return h(
          'div',
          { 'aria-busy': loading && context.connected },
          failed &&
            h(
              'p',
              { role: 'alert' },
              t.error,
              ' ',
              h(
                host.components.Button,
                {
                  variant: 'secondary', size: 'sm',
                  onClick: () => (retryState.value = retryState.value + 1),
                  disabled: !context.connected,
                },
                t.retry,
              ),
            ),
          loading && context.connected && h('p', { role: 'status' }, t.loading),
          data?.total === 0 && !loading && !failed && h('p', null, empty),
          ...(data?.items ?? []).map((item, index) => renderItem(item, page * 20 + index)),
          data &&
            data.total > 20 &&
            h(
              'nav',
              { 'aria-label': `${t.title} · ${action}` },
              h(
                host.components.Button,
                {
                  variant: 'secondary', size: 'sm',
                  disabled: page === 0 || loading || !context.connected,
                  onClick: () => {
                    current.current = null;
                    dataState.value = null;
                    pageState.value = pageState.value - 1;
                  },
                },
                t.previous,
              ),
              h('span', null, `${page + 1} / ${Math.ceil(data.total / 20)}`),
              h(
                host.components.Button,
                {
                  variant: 'secondary', size: 'sm',
                  disabled: (page + 1) * 20 >= data.total || loading || !context.connected,
                  onClick: () => {
                    current.current = null;
                    dataState.value = null;
                    pageState.value = pageState.value + 1;
                  },
                },
                t.next,
              ),
            ),
        );
      };
    },
    { name: 'Page', inheritAttrs: false },
  );
  const Text = defineComponent(
    (_, { attrs }) => {
      const contentState = shallowRef('');
      const offsetState = shallowRef(0);
      const dataState = shallowRef(null);
      const failedState = shallowRef(false);
      const loadingState = shallowRef(true);
      const retryState = shallowRef(0);
      const latest = { current: -1 };
      const subscribe1 = useSubscription();
      const subscribe2 = useSubscription();
      const subscribe3 = useSubscription();
      return () => {
        const { context, args, t, revision } = attrs;

        const content = contentState.value;
        const offset = offsetState.value;
        const data = dataState.value;
        const failed = failedState.value;
        const loading = loadingState.value;
        const retry = retryState.value;

        const key = JSON.stringify(args);
        subscribe1(() => {
          latest.current = -1;
          if (!context.connected || args.changeIndex !== undefined || args.field === 'brief') return;
          return context.subscribeAction('group_changed', (update) => {
            if (
              update.group?.id !== args.groupId ||
              !Number.isSafeInteger(update.revision) ||
              update.revision <= latest.current
            )
              return;
            latest.current = update.revision;
            offsetState.value = 0;
            contentState.value = '';
            dataState.value = null;
            retryState.value = retryState.value + 1;
          });
        }, [context.subscribeAction, context.connected, key]);
        subscribe2(() => {
          offsetState.value = 0;
          contentState.value = '';
          dataState.value = null;
        }, [key, revision]);
        subscribe3(() => {
          if (!context.connected) return;
          const controller = new AbortController();
          loadingState.value = true;
          failedState.value = false;
          context
            .invoke('text', { ...JSON.parse(key), offset, limit: 8192 }, controller.signal)
            .then((value) => {
              if (controller.signal.aborted) return;
              if (value.revision < latest.current) {
                retryState.value = retryState.value + 1;
                return;
              }
              latest.current = value.revision;
              contentState.value = ((previous) =>
                offset === 0 ? value.text : previous.slice(0, offset) + value.text)(contentState.value);
              dataState.value = value;
              loadingState.value = false;
            })
            .catch(() => {
              if (!controller.signal.aborted) {
                failedState.value = true;
                loadingState.value = false;
              }
            });
          return () => controller.abort();
        }, [context.invoke, context.connected, key, offset, revision, retry]);
        return h(
          'div',
          null,
          h('p', null, content),
          loading && context.connected && h('p', { role: 'status' }, t.loading),
          failed &&
            h(
              'p',
              { role: 'alert' },
              t.error,
              ' ',
              h(
                host.components.Button,
                {
                  variant: 'secondary', size: 'sm',
                  disabled: !context.connected,
                  onClick: () => (retryState.value = retryState.value + 1),
                },
                t.retry,
              ),
            ),
          data &&
            Number.isInteger(data.nextOffset) &&
            data.nextOffset > offset &&
            data.nextOffset < data.total &&
            h(
              host.components.Button,
              {
                variant: 'secondary', size: 'sm',
                disabled: loading || !context.connected,
                onClick: () => (offsetState.value = data.nextOffset),
              },
              t.more,
            ),
        );
      };
    },
    { name: 'Text', inheritAttrs: false },
  );
  const Node = defineComponent(
    (_, { attrs }) => {
      const failedState = shallowRef(false);
      const openingState = shallowRef(false);
      return () => {
        const { node, context, args, t, revision } = attrs;

        const failed = failedState.value;
        const opening = openingState.value;
        const open = async () => {
          if (opening) return;
          openingState.value = true;
          failedState.value = false;
          try {
            await context.openAgent(node.mateId);
          } catch {
            if (!host.signal.aborted) failedState.value = true;
          } finally {
            if (!host.signal.aborted) openingState.value = false;
          }
        };
        return h(
          'article',
          null,
          h('header', null, h('code', null, node.id), h('span', null, status(t, node.state))),
          h(
            Disclosure,
            { label: t.description },
            h(Text, { context, t, revision, args: { ...args, nodeId: node.id, field: 'description' } }),
          ),
          h(
            'p',
            { class: 'bg-muted' },
            `${t.dependencies}: ${(node.dependsOn ?? []).join(', ') || t.independent}`,
          ),
          node.mateId &&
            context.openAgent &&
            h(
              host.components.Button,
              { variant: 'secondary', size: 'sm', onClick: open, disabled: opening || !context.connected },
              `${t.mate} · ${node.mateId}`,
            ),
          failed && h('p', { role: 'alert' }, t.navigationError),
          h('p', { class: 'bg-muted' }, `${t.retries}: ${node.retries ?? 0}`),
          node.requestId && h('p', { class: 'bg-muted' }, `${t.request}: ${node.requestId}`),
          node.dispatchId && h('p', { class: 'bg-muted' }, `${t.dispatch}: ${node.dispatchId}`),
          node.reportLength > 0 &&
            h(
              Disclosure,
              { label: t.report },
              h('p', { class: 'bg-muted' }, t.completedHint),
              h(Text, { context, t, revision, args: { ...args, nodeId: node.id, field: 'report' } }),
            ),
        );
      };
    },
    { name: 'Node', inheritAttrs: false },
  );
  function Group({ group, context, t, revision }) {
    const args = { groupId: group.id };
    return h(
      'section',
      null,
      h('header', null, h('strong', null, t.title), h('span', null, status(t, group.state))),
      h('p', { class: 'bg-muted' }, group.id),
      group.historical && h('p', { class: 'bg-muted' }, t.legacy),
      !group.live && h('p', { class: 'bg-muted' }, t.inactive),
      h(Disclosure, { label: t.brief }, h(Text, { context, t, revision, args: { ...args, field: 'brief' } })),
      h(Page, {
        context,
        t,
        revision,
        action: 'nodes',
        args,
        empty: t.unknown,
        renderItem: (node) => h(Node, { key: node.id, node, context, args, t, revision }),
      }),
      (group.changeCount == null || group.changeCount > 0) &&
        h(
          Disclosure,
          { label: group.changeCount == null ? t.history : `${t.history} (${group.changeCount})` },
          h(Page, {
            context,
            t,
            revision,
            action: 'changes',
            args,
            renderItem: (change) =>
              h(
                Disclosure,
                {
                  key: change.index,
                  label: `${new Date(change.at).toLocaleString(context.locale)} · ${status(t, change.state)} · ${change.nodeCount}`,
                },
                h(Page, {
                  context,
                  t,
                  revision,
                  action: 'changeNodes',
                  args: { ...args, changeIndex: change.index },
                  renderItem: (node) =>
                    h(Node, {
                      key: node.id,
                      node,
                      context,
                      t,
                      revision,
                      args: { ...args, changeIndex: change.index },
                    }),
                }),
              ),
          }),
        ),
    );
  }
  const Panel = defineComponent(
    (_, { attrs }) => {
      const revisionState = shallowRef(0);
      const refresh = () => {
        revisionState.value++;
      };
      const subscribe1 = useSubscription();
      return () => {
        const { context, onCount } = attrs;

        const t = translations[context.locale.startsWith('zh') ? 'zh' : 'en'];
        const revision = revisionState.value;

        subscribe1(() => context.subscribeRecovery(refresh), [context.subscribeRecovery, refresh]);
        return h(
          'div',
          { class: 'builtin-groups' },
          h('style', null, css),
          !context.connected && h('p', { role: 'status' }, t.offline),
          h(Page, {
            key: `${context.session}:${context.agent}`,
            context,
            t,
            revision,
            action: 'list',
            args: {},
            onCount,
            renderItem: (group) => h(Group, { key: group.id, group, context, t, revision }),
          }),
        );
      };
    },
    { name: 'Panel', inheritAttrs: false },
  );
  host.registerInspector('groups', { en: translations.en.title, zh: translations.zh.title }, Panel);
}
