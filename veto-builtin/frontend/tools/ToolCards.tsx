import { Vue } from './runtime';
import { DetailCallCard, Fields, StructuredToolResult, WebFetchResult, WebSearchResult } from './ToolDetailViews';
import { ExpandableText, previewRegion, TEXT_PREVIEW_CHARACTERS } from './ExpandableText';

import { useI18n } from './runtime';
import {
  GREP_NO_MATCHES,
  GROUP_TOOLS,
  MEMORY_TOOLS,
  parseCommandOutput,
  parseFileToolStatus,
  parseGrepContent,
  parseGrepSearchArgs,
  parseListDirArgs,
  parseListDirContent,
  parseLoadSkillArgs,
  parseReplaceFileArgs,
  parseRunCommandArgs,
  parseTaskStarted,
  parseTaskStatusArgs,
  parseTaskStatusContent,
  parseTaskStopArgs,
  parseViewFileArgs,
  parseViewFileContent,
  parseWriteFileArgs,
  toolSummary,
  type GrepSearchArgs,
  type ReplaceFileArgs,
  type RunCommandArgs,
  type ViewFileArgs,
  type WriteFileArgs,
} from './toolContent';
import { CodeHighlight } from './runtime';
import { StreamingMarkdown } from './runtime';

/**
 * ToolCards — special-case renderers for the native/agent tool ledger
 * entries (run_command, the file tools, view_file, list_dir, grep_search,
 * load_skill, think, memory + group tools). They reuse the ledger card shell
 * (bg-panel + border-rule, mono header) and the fixed dark code surface so
 * they sit naturally next to the generic renderings in LedgerEntry. The
 * generic JSON card remains for unknown tools.
 */

/** Fixed dark-surface text colors, same pair CodeHighlight's toolbar uses. */
const CODE_TEXT = 'text-[#DDE3EA]';
const CODE_MUTED = 'text-[#7A8694]';

const CardShell = (
  {
    header,
  }: {
    header: import('vue').VNodeChild;
  },
  { slots }: import('vue').SetupContext,
) => (
  <div class="bg-panel border border-rule rounded-lg overflow-hidden">
    <div class="px-3 py-1.5 border-b border-rule font-mono text-xs flex items-center gap-2 min-w-0">{header}</div>
    {slots.default?.()}
  </div>
);

const Chip = (
  {
    className = '',
    title,
  }: {
    className?: string;
    title?: string;
  },
  { slots }: import('vue').SetupContext,
) => (
  <span
    title={title}
    class={`text-[10px] uppercase tracking-wider rounded px-1.5 py-0.5 border border-rule text-dim shrink-0 ${className}`}
  >
    {slots.default?.()}
  </span>
);

// ---- run_command ----

/** run_command TOOL_CALL: terminal-style card, one `$ …` prompt line per command. */
export const RunCommandCallCard = ({ command }: { command: RunCommandArgs }) => {
  const { t } = useI18n();
  const showConnect = command.connect !== null && command.connect !== 'STOP_ON_FAILURE';
  return (
    <CardShell
      header={
        <>
          <span class="text-accent shrink-0">run_command</span>
          {showConnect && <Chip>{() => command.connect}</Chip>}
          {command.timeout !== null && (
            <Chip title={t('tool.timeout')}>
              {() =>
                command.timeout === 0 ? t('tool.timeoutNoCap') : t('tool.timeoutValue', { s: command.timeout })
              }
            </Chip>
          )}
        </>
      }
    >
      {() => (
        <>
          <div {...previewRegion()} class="code-surface bg-codebg px-3 py-2 font-mono text-xs leading-relaxed max-h-64 overflow-y-auto">
            <ExpandableText
              text={command.commands
                .map((cmd) =>
                  [cmd.executable, ...cmd.args]
                    .map((part) => (/[\s"']/.test(part) || part === '' ? JSON.stringify(part) : part))
                    .join(' '),
                )
                .join('\n')}
              render={(visible: string) =>
                visible
                  .split('\n')
                  .filter((line) => line !== '')
                  .map((line, index) => (
                    <div key={index} class="whitespace-pre-wrap break-words">
                      <span class={`${CODE_MUTED} select-none`}>$ </span>
                      <span class={CODE_TEXT}>{line}</span>
                    </div>
                  ))
              }
            />
            {command.cwd !== null && (
              <div class={`mt-1 text-[11px] ${CODE_MUTED} whitespace-pre-wrap break-words`}>
                {t('tool.cwd')}: {command.cwd}
              </div>
            )}
          </div>
        </>
      )}
    </CardShell>
  );
};

/** run_command TOOL_RESPONSE: terminal output; stderr in verdict tone, exit code as a badge. */
export const RunCommandResultView = ({ text }: { text: string }) => {
  const { t } = useI18n();
  const output = parseCommandOutput(text);
  return (
    <div {...previewRegion()} class="mt-1 code-surface bg-codebg border border-rule rounded-lg p-2 font-mono text-xs max-h-64 overflow-y-auto">
      {output.stdout.length > 0 && (
        <ExpandableText embedded={true} text={output.stdout} className={`whitespace-pre-wrap break-words ${CODE_TEXT}`} />
      )}
      {output.stderr !== null && output.stderr.length > 0 && (
        <>
          <div class={`text-[10px] ${CODE_MUTED} select-none`}>[stderr]</div>
          <ExpandableText embedded={true} text={output.stderr} className="whitespace-pre-wrap break-words text-verdict" />
        </>
      )}
      {output.exitCode !== null && (
        <span
          class={`inline-block mt-1 px-1.5 py-0.5 rounded text-[10px] ${
            output.exitCode === 0 ? 'bg-pass/15 text-pass' : 'bg-verdict/15 text-verdict'
          }`}
        >
          {t('tool.exitCode', { code: output.exitCode })}
        </span>
      )}
    </div>
  );
};

// ---- run_task / view_task / stop_task (background tasks) ----

/** run_task TOOL_CALL: terminal-style card like run_command, flagged as a background task. */
export const RunTaskCallCard = ({ command }: { command: RunCommandArgs }) => {
  const { t } = useI18n();
  return (
    <CardShell
      header={
        <>
          <span class="text-accent shrink-0">run_task</span>
          <Chip className="text-pass border-pass/40">{() => t('tool.task')}</Chip>
          {command.timeout !== null && (
            <Chip title={t('tool.timeout')}>
              {() =>
                command.timeout === 0 ? t('tool.timeoutNoCap') : t('tool.timeoutValue', { s: command.timeout })
              }
            </Chip>
          )}
        </>
      }
    >
      {() => (
        <>
          <div {...previewRegion()} class="code-surface bg-codebg px-3 py-2 font-mono text-xs leading-relaxed max-h-64 overflow-y-auto">
            <ExpandableText
              text={command.commands
                .map((cmd) =>
                  [cmd.executable, ...cmd.args]
                    .map((part) => (/[\s"']/.test(part) || part === '' ? JSON.stringify(part) : part))
                    .join(' '),
                )
                .join('\n')}
              render={(visible: string) =>
                visible
                  .split('\n')
                  .filter((line) => line !== '')
                  .map((line, index) => (
                    <div key={index} class="whitespace-pre-wrap break-words">
                      <span class={`${CODE_MUTED} select-none`}>$ </span>
                      <span class={CODE_TEXT}>{line}</span>
                    </div>
                  ))
              }
            />
            {command.cwd !== null && (
              <div class={`mt-1 text-[11px] ${CODE_MUTED} whitespace-pre-wrap break-words`}>
                {t('tool.cwd')}: {command.cwd}
              </div>
            )}
          </div>
        </>
      )}
    </CardShell>
  );
};

/** run_task TOOL_RESPONSE: a started-task chip (taskId + pid). */
export const TaskStartedView = ({ text }: { text: string }) => {
  const { t } = useI18n();
  const started = parseTaskStarted(text);
  if (started === null) return <PlainResultBody text={text} />;
  return (
    <div class="mt-1 flex flex-wrap items-center gap-2">
      <span class="inline-flex items-center gap-1.5 px-2 py-1 rounded-md bg-pass/10 border border-pass/30 text-xs text-pass">
        <span class="w-1.5 h-1.5 rounded-full bg-pass animate-pulse" />
        {t('tool.taskStarted')}
      </span>
      <span class="font-mono text-xs text-paper">{started.taskId}</span>
      {started.pid !== null && <Chip>{() => <>pid {started.pid}</>}</Chip>}
      {started.command !== null && (
        <div class="w-full">
          <ExpandableText embedded={true} text={started.command} className="whitespace-pre-wrap break-words text-xs font-mono" />
        </div>
      )}
      {started.cwd !== null && (
        <p class="w-full text-xs text-dim break-all">
          {t('tool.cwd')}: {started.cwd}
        </p>
      )}
    </div>
  );
};

/** view_task / stop_task TOOL_CALL: a taskId chip (or "all tasks" when taskId omitted). */
export const TaskRefCallCard = ({ toolName, taskId }: { toolName: string; taskId: string | null }) => (
  <CardShell
    header={
      <>
        <span class="text-accent shrink-0">{toolName}</span>
        <Chip className="normal-case">{() => (taskId !== null ? taskId : '· all ·')}</Chip>
      </>
    }
  >
    {() => null}
  </CardShell>
);

/** view_task / stop_task TOOL_RESPONSE: alive/exit status + recent output (when present). */
export const TaskStatusResultView = ({ text }: { text: string }) => {
  const { t } = useI18n();
  const status = parseTaskStatusContent(text);
  if (status === null) return <PlainResultBody text={text} />;
  if ('count' in status) {
    if (text.length > TEXT_PREVIEW_CHARACTERS) return <PlainResultBody text={text} />;
    return (
      <div class="space-y-2">
        <p class="text-xs font-mono text-dim">{t('tool.taskCount', { count: status.count })}</p>
        {status.tasks.map((task) => (
          <TaskStatusResultView key={task.taskId} text={JSON.stringify(task)} />
        ))}
      </div>
    );
  }
  return (
    <div class="mt-1 space-y-1">
      <div class="flex flex-wrap items-center gap-2">
        <span class="font-mono text-xs text-paper">{status.taskId}</span>
        {status.alive ? (
          <span class="inline-flex items-center gap-1.5 text-xs text-pass">
            <span class="w-1.5 h-1.5 rounded-full bg-pass animate-pulse" />
            {t('tool.taskAlive')}
          </span>
        ) : (
          <Chip>{() => t('tool.taskExit', { code: status.exitCode ?? -1 })}</Chip>
        )}
      </div>
      <Fields
        values={Object.fromEntries(
          Object.entries(status).filter(([key]) => !['taskId', 'alive', 'exitCode', 'recentOutput'].includes(key)),
        )}
      />
      {status.recentOutput !== null && status.recentOutput.length > 0 && (
        <ExpandableText
          text={status.recentOutput}
          className={`code-surface bg-codebg border border-rule rounded-lg p-2 font-mono text-xs whitespace-pre-wrap break-words max-h-48 overflow-y-auto ${CODE_TEXT}`}
        />
      )}
    </div>
  );
};

// ---- write_to_file / replace_file_content ----

/** write_to_file TOOL_CALL: path header (+ overwrite badge) over a scrollable code block. */
export const WriteFileCallCard = ({ args }: { args: WriteFileArgs }) => {
  const { t } = useI18n();
  return (
    <CardShell
      header={
        <>
          <span class="text-accent shrink-0">write_to_file</span>
          <span class="text-paper truncate">{args.absolutePath}</span>
          {args.overwrite && <Chip>{() => t('tool.overwrite')}</Chip>}
        </>
      }
    >
      {() => (
        <>
          <div {...previewRegion()} class="max-h-96 overflow-y-auto">
            <ExpandableText
              text={args.codeContent}
              render={(code: string) => <CodeHighlight code={code} language="text" showLineNumbers={false} />}
            />
          </div>
        </>
      )}
    </CardShell>
  );
};

/** replace_file_content TOOL_CALL: path header over stacked old (red) / new (green) blocks. */
export const ReplaceFileCallCard = ({ args }: { args: ReplaceFileArgs }) => {
  const { t } = useI18n();
  return (
    <CardShell
      header={
        <>
          <span class="text-accent shrink-0">replace_file_content</span>
          <span class="text-paper truncate">{args.absolutePath}</span>
        </>
      }
    >
      {() => (
        <>
          <div class="p-2 space-y-2">
            <div>
              <div class="text-[10px] uppercase tracking-wider text-dim mb-1">{t('tool.replaceBefore')}</div>
              <ExpandableText
                text={args.targetContent}
                className="font-mono text-xs text-paper whitespace-pre-wrap break-words bg-verdict/10 border-l-2 border-verdict rounded-r p-2 max-h-48 overflow-y-auto"
              />
            </div>
            <div>
              <div class="text-[10px] uppercase tracking-wider text-dim mb-1">{t('tool.replaceAfter')}</div>
              <ExpandableText
                text={args.replacementContent}
                className="font-mono text-xs text-paper whitespace-pre-wrap break-words bg-pass/10 border-l-2 border-pass rounded-r p-2 max-h-48 overflow-y-auto"
              />
            </div>
          </div>
        </>
      )}
    </CardShell>
  );
};

// ---- view_file ----

/** view_file TOOL_CALL: file path + optional :start-end range chip. */
export const ViewFileCallCard = ({ args }: { args: ViewFileArgs }) => (
  <CardShell
    header={
      <>
        <span class="text-accent shrink-0">view_file</span>
        <span class="text-paper truncate" title={args.path}>
          {args.path}
        </span>
        {(args.startLine !== null || args.endLine !== null) && (
          <Chip>
            {() => (
              <>
                :{args.startLine ?? ''}-{args.endLine ?? ''}
              </>
            )}
          </Chip>
        )}
      </>
    }
  >
    {() => null}
  </CardShell>
);

/** view_file TOOL_RESPONSE: code lines with a real line-number gutter. */
export const ViewFileResultView = ({ text }: { text: string }) => (
  <ExpandableText
    text={text}
    render={(visible: string) => {
      const lines = parseViewFileContent(visible);
      if (lines === null) return null;
      const gutterWidth = `${String(lines[lines.length - 1]?.n ?? 1).length + 1}ch`;
      return (
        <div {...previewRegion()} class="code-surface bg-codebg border border-rule rounded-lg px-3 py-2 font-mono text-xs max-h-80 overflow-y-auto">
          {lines.map((line) => (
            <div key={line.n} class="flex whitespace-pre-wrap break-words">
              <span class={`${CODE_MUTED} text-right select-none shrink-0 pr-3`} style={{ minWidth: gutterWidth }}>
                {line.n}
              </span>
              <span class={CODE_TEXT}>{line.text}</span>
            </div>
          ))}
        </div>
      );
    }}
  />
);

// ---- list_dir ----

const FolderGlyph = ({ className = '' }: { className?: string }) => (
  <svg class={className} fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path
      stroke-linecap="round"
      stroke-linejoin="round"
      stroke-width={2}
      d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2V7z"
    />
  </svg>
);

const FileGlyph = ({ className = '' }: { className?: string }) => (
  <svg class={className} fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path
      stroke-linecap="round"
      stroke-linejoin="round"
      stroke-width={2}
      d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"
    />
  </svg>
);

/** list_dir TOOL_CALL: folder glyph + directory path. */
export const ListDirCallCard = ({ path }: { path: string }) => (
  <CardShell
    header={
      <>
        <span class="text-accent shrink-0">list_dir</span>
        <FolderGlyph className="w-3.5 h-3.5 text-dim shrink-0" />
        <span class="text-paper truncate" title={path}>
          {path}
        </span>
      </>
    }
  >
    {() => null}
  </CardShell>
);

/** list_dir TOOL_RESPONSE: compact listing; directories stand out from files. */
export const ListDirResultView = ({ text }: { text: string }) => (
  <ExpandableText
    text={text}
    render={(visible: string) => {
      const entries = parseListDirContent(visible);
      if (entries === null) return null;
      return (
        <div {...previewRegion()} class="bg-panel border border-rule rounded-lg px-3 py-2 max-h-64 overflow-y-auto">
          {entries.map((entry) => (
            <div key={`${entry.isDir ? 'd' : 'f'}:${entry.name}`} class="flex items-center gap-1.5 py-0.5">
              {entry.isDir ? (
                <FolderGlyph className="w-3.5 h-3.5 text-accent/70 shrink-0" />
              ) : (
                <FileGlyph className="w-3.5 h-3.5 text-dim/60 shrink-0" />
              )}
              <span
                class={`font-mono text-xs truncate ${entry.isDir ? 'text-paper' : 'text-dim'}`}
                title={entry.name}
              >
                {entry.name}
                {entry.isDir && '/'}
              </span>
            </div>
          ))}
        </div>
      );
    }}
  />
);

// ---- grep_search ----

/** grep_search TOOL_CALL: quoted query + search path + include/-i chips. */
export const GrepSearchCallCard = ({ args }: { args: GrepSearchArgs }) => (
  <CardShell
    header={
      <>
        <span class="text-accent shrink-0">grep_search</span>
        <span class="text-paper truncate" title={args.query}>
          &ldquo;{args.query}&rdquo;
        </span>
      </>
    }
  >
    {() => (
      <>
        <div class="px-3 py-2 flex flex-wrap items-center gap-1.5">
          <span class="font-mono text-[11px] text-dim truncate" title={args.searchPath}>
            {args.searchPath}
          </span>
          {args.caseInsensitive && <Chip>{() => <>Aa</>}</Chip>}
          {args.includes.map((glob) => (
            <Chip key={glob}>{() => glob}</Chip>
          ))}
        </div>
      </>
    )}
  </CardShell>
);

/** grep_search TOOL_RESPONSE: path:line: text rows; muted empty state. */
export const GrepResultView = ({ text }: { text: string }) => (
  <ExpandableText
    text={text}
    render={(visible: string) => {
      if (visible === GREP_NO_MATCHES) {
        return <p class="text-xs font-mono text-dim/70 italic">{GREP_NO_MATCHES}</p>;
      }
      const rows = parseGrepContent(visible);
      if (rows === null) return null;
      return (
        <div {...previewRegion()} class="bg-panel border border-rule rounded-lg px-3 py-2 max-h-80 overflow-y-auto">
          {rows.map((row, index) => (
            <div key={index} class="font-mono text-xs whitespace-pre-wrap break-words py-0.5">
              <span class="text-dim">{row.path}</span>
              <span class="text-accent">:{row.line}</span>
              <span class="text-paper/80">: {row.text}</span>
            </div>
          ))}
        </div>
      );
    }}
  />
);

// ---- load_skill ----

/** load_skill TOOL_CALL: skill name chip. */
export const LoadSkillCallCard = ({ skillName }: { skillName: string }) => (
  <CardShell
    header={
      <>
        <span class="text-accent shrink-0">load_skill</span>
        <Chip className="normal-case">{() => skillName}</Chip>
      </>
    }
  >
    {() => null}
  </CardShell>
);

/** load_skill TOOL_RESPONSE: the skill body as markdown. */
export const LoadSkillResultView = ({ text }: { text: string }) => {
  if (text.startsWith('{')) return <PlainResultBody text={text} />;
  return (
    <div {...previewRegion()} class="bg-panel border border-rule rounded-lg px-3 py-2 max-h-96 overflow-y-auto">
      <ExpandableText
        text={text}
        render={(content: string) => <StreamingMarkdown content={content} isStreaming={false} />}
      />
    </div>
  );
};

// ---- think / memory / group tools ----

/** think TOOL_CALL: a bare dim row — no card chrome, its result is empty. */
export const ThinkRow = () => {
  const { t } = useI18n();
  return (
    <span class="inline-flex items-center gap-1.5 text-xs text-dim italic py-1">
      <span class="w-1.5 h-1.5 rounded-full bg-dim/50" />
      {t('tool.thinking')}
    </span>
  );
};

/** Memory tools render as compact one-line rows. */
export const MemoryToolRow = ({
  toolName,
  args,
}: {
  toolName: string;
  args: Record<string, unknown> | undefined;
}) => {
  const summary = toolSummary(toolName, args);
  return (
    <div class="flex items-center gap-2 py-1 min-w-0">
      <svg class="w-3 h-3 text-dim shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width={2} d="M12 3l7 9-7 9-7-9 7-9z" />
      </svg>
      <span class="font-mono text-xs text-dim shrink-0">{toolName}</span>
      {summary !== '' && (
        <span class="text-xs text-paper/70 truncate" title={summary}>
          {summary}
        </span>
      )}
    </div>
  );
};

/** Group/DAG tools (create_group / …): delegation-style card. */
export const DelegationCallCard = ({
  toolName,
  args,
}: {
  toolName: string;
  args: Record<string, unknown> | undefined;
}) => {
  const summary = toolSummary(toolName, args);
  return (
    <CardShell
      header={
        <>
          <span class="text-accent shrink-0">{toolName}</span>
          {summary !== '' && (
            <span class="text-paper/80 truncate" title={summary}>
              {summary}
            </span>
          )}
        </>
      }
    >
      {() => null}
    </CardShell>
  );
};

/** Compact path-centric cards for find/move/delete, with raw JSON fallback kept in the dispatcher. */
const PathOperationCallCard = ({
  toolName,
  primary,
  secondary,
  badge,
}: {
  toolName: string;
  primary: string;
  secondary?: string;
  badge?: string;
}) => (
  <CardShell
    header={
      <>
        <span class="text-accent shrink-0">{toolName}</span>
        {badge !== undefined && <Chip>{() => badge}</Chip>}
      </>
    }
  >
    {() => (
      <>
        <div class="code-surface bg-codebg px-3 py-2 font-mono text-xs text-paper">
          <div class="break-all">{primary}</div>
          {secondary !== undefined && (
            <div class="mt-1 flex gap-2 break-all text-dim">
              <span aria-hidden="true">→</span>
              <span>{secondary}</span>
            </div>
          )}
        </div>
      </>
    )}
  </CardShell>
);

const JsonResultView = ({ text }: { text: string }) => {
  try {
    const value: unknown = JSON.parse(text);
    return (
      <div class="mt-1 overflow-hidden rounded-lg border border-rule code-surface bg-codebg">
        <ExpandableText
          text={JSON.stringify(value, null, 2)}
          render={(code: string) => <CodeHighlight code={code} language="json" showLineNumbers={false} />}
        />
      </div>
    );
  } catch {
    return <PlainResultBody text={text} />;
  }
};

// ---- Dispatcher ----

/** The generic tool-call card: tool-name header over the raw args JSON. */
export const GenericToolCallCard = ({
  toolName,
  args,
}: {
  toolName: string;
  args: Record<string, unknown> | undefined;
}) => (
  <CardShell header={<span class="text-accent">{toolName}</span>}>
    {() =>
      args !== undefined &&
      Object.keys(args).length > 0 && (
        <ExpandableText
          text={JSON.stringify(args, null, 2)}
          render={(code: string) => <CodeHighlight code={code} language="json" showLineNumbers={false} />}
        />
      )
    }
  </CardShell>
);

/**
 * The ONE tool-call card used everywhere a tool call renders — ledger
 * TOOL_CALL entries and pending-veto cards alike. Well-known tools get their
 * special card; anything else (or unparseable args) falls back to the
 * generic JSON card.
 */
const ToolCallPreview = ({ toolName, args }: { toolName: string; args: Record<string, unknown> | undefined }) => {
  if (
    [
      'web_search',
      'web_fetch',
      'web_read',
      'inspect_group',
      'create_group',
      'create_mate',
      'create_task',
      'create_monitor',
      'inspect_monitor',
      'pause_monitor',
      'resume_monitor',
      'cancel_monitor',
      'post_message',
      'input_task',
    ].includes(toolName)
  )
    return <DetailCallCard toolName={toolName} args={args} />;
  if (toolName === 'run_command') {
    const command = parseRunCommandArgs(args);
    if (command !== null) return <RunCommandCallCard command={command} />;
  } else if (toolName === 'run_task') {
    const command = parseRunCommandArgs(args);
    if (command !== null) return <RunTaskCallCard command={command} />;
  } else if (toolName === 'view_task') {
    return <TaskRefCallCard toolName={toolName} taskId={parseTaskStatusArgs(args).taskId} />;
  } else if (toolName === 'stop_task') {
    return <TaskRefCallCard toolName={toolName} taskId={parseTaskStopArgs(args)} />;
  } else if (toolName === 'write_to_file') {
    const write = parseWriteFileArgs(args);
    if (write !== null) return <WriteFileCallCard args={write} />;
  } else if (toolName === 'replace_file_content') {
    const replace = parseReplaceFileArgs(args);
    if (replace !== null) return <ReplaceFileCallCard args={replace} />;
  } else if (toolName === 'view_file') {
    const view = parseViewFileArgs(args);
    if (view !== null) return <ViewFileCallCard args={view} />;
  } else if (toolName === 'list_dir') {
    const dir = parseListDirArgs(args);
    if (dir !== null) return <ListDirCallCard path={dir} />;
  } else if (toolName === 'grep_search') {
    const grep = parseGrepSearchArgs(args);
    if (grep !== null) return <GrepSearchCallCard args={grep} />;
  } else if (toolName === 'load_skill') {
    const skill = parseLoadSkillArgs(args);
    if (skill !== null) return <LoadSkillCallCard skillName={skill} />;
  } else if (toolName === 'think') {
    return <ThinkRow />;
  } else if (
    toolName === 'find_files' &&
    args !== undefined &&
    typeof args.absolutePath === 'string' &&
    typeof args.pattern === 'string'
  ) {
    return <PathOperationCallCard toolName={toolName} primary={args.absolutePath} badge={args.pattern} />;
  } else if (
    toolName === 'move_path' &&
    args !== undefined &&
    typeof args.sourceAbsolutePath === 'string' &&
    typeof args.destinationAbsolutePath === 'string'
  ) {
    return (
      <PathOperationCallCard
        toolName={toolName}
        primary={args.sourceAbsolutePath}
        secondary={args.destinationAbsolutePath}
      />
    );
  } else if (toolName === 'delete_path' && args !== undefined && typeof args.absolutePath === 'string') {
    return (
      <PathOperationCallCard
        toolName={toolName}
        primary={args.absolutePath}
        badge={args.recursive === true ? 'recursive' : 'single'}
      />
    );
  } else if (MEMORY_TOOLS.includes(toolName)) {
    return <MemoryToolRow toolName={toolName} args={args} />;
  } else if (GROUP_TOOLS.includes(toolName)) {
    return <DelegationCallCard toolName={toolName} args={args} />;
  }
  return <GenericToolCallCard toolName={toolName} args={args} />;
};

export const ToolCallCard = ToolCallPreview;

/**
 * The ONE tool-call row used everywhere a tool call renders - ledger TOOL_CALL entries and
 * pending-veto cards alike. It is a bare `flex gap-3` row: a left tag column (a turn tag for a
 * confirmed call, a verdict stamp for a pending HITL call) over the shared {@link ToolCallCard}.
 * An optional `footer` (the HITL decision buttons) renders below the SAME card, so the card itself
 * is identical in both states - only the tag + footer differ.
 */
export const ToolCallRow = ({
  tag,
  toolName,
  args,
  footer,
  className = '',
}: {
  tag: import('vue').VNodeChild;
  toolName: string;
  args: Record<string, unknown> | undefined;
  footer?: import('vue').VNodeChild;
  className?: string;
}) => (
  <div class={`ledger-enter flex gap-3 py-2 ${className}`}>
    {tag}
    <div class="min-w-0 flex-1">
      <ToolCallCard toolName={toolName} args={args} />
      {footer != null && <div class="mt-2">{footer}</div>}
    </div>
  </div>
);

/** The default collapsible result body (plain pre-wrap on the panel surface). */
export const PlainResultBody = ({ text }: { text: string }) => <ExpandableText text={text} />;

/**
 * The ONE tool-result body for collapsible tool_result entries, keyed on the
 * producing tool. Unknown tools get the plain pre-wrap body.
 */
export const ToolResultBody = ({
  toolName,
  text,
  success,
}: {
  toolName: string | undefined;
  text: string;
  success?: boolean;
}) => {
  const { t } = useI18n();
  if (success === false && toolName !== 'run_command') return <PlainResultBody text={text} />;
  if (toolName === 'web_search') return <WebSearchResult text={text} />;
  // web_read is retained only for rendering earlier session records.
  if (toolName === 'web_fetch' || toolName === 'web_read') return <WebFetchResult text={text} />;
  if (toolName === 'write_to_file' || toolName === 'replace_file_content')
    return <FileToolStatusChip text={text} />;
  if (text === '' && ['think', 'create_group', 'disband_group'].includes(toolName ?? ''))
    return <p class="text-xs text-dim">{t('tool.completed')}</p>;
  if (toolName === 'run_command') return <RunCommandResultView text={text} />;
  if (toolName === 'run_task') return <TaskStartedView text={text} />;
  if (toolName === 'view_task') return <TaskStatusResultView text={text} />;
  if (toolName === 'stop_task') return <TaskStatusResultView text={text} />;
  if (toolName === 'view_file') return <ViewFileResultView text={text} />;
  if (toolName === 'list_dir') return <ListDirResultView text={text} />;
  if (toolName === 'grep_search') return <GrepResultView text={text} />;
  if (toolName === 'load_skill') return <LoadSkillResultView text={text} />;
  if (
    toolName === 'find_files' ||
    toolName === 'move_path' ||
    toolName === 'delete_path' ||
    toolName === 'input_task'
  ) {
    return <StructuredToolResult toolName={toolName} text={text} />;
  }
  if (MEMORY_TOOLS.includes(toolName ?? '') || GROUP_TOOLS.includes(toolName ?? ''))
    return <PlainResultBody text={text} />;
  return <JsonResultView text={text} />;
};

/**
 * write_to_file / replace_file_content TOOL_RESPONSE: compact status chip.
 * Falls back to plain pre-wrap text when the body is not the compact JSON.
 */
export const FileToolStatusChip = ({ text }: { text: string }) => {
  if (text.length > TEXT_PREVIEW_CHARACTERS) return <PlainResultBody text={text} />;
  const status = parseFileToolStatus(text);
  if (status === null) {
    return <PlainResultBody text={text} />;
  }
  if (status.ok) {
    return (
      <span class="inline-flex items-center gap-1.5 px-2 py-1 rounded-md bg-pass/10 border border-pass/30 text-xs min-w-0 max-w-full">
        <svg class="w-3.5 h-3.5 text-pass shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width={2} d="M5 13l4 4L19 7" />
        </svg>
        <span class="font-mono text-paper break-all">{status.file}</span>
      </span>
    );
  }
  return (
    <span class="inline-flex items-center gap-1.5 px-2 py-1 rounded-md bg-verdict/10 border border-verdict/30 text-xs text-verdict min-w-0 max-w-full break-words">
      <svg class="w-3.5 h-3.5 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width={2} d="M6 18L18 6M6 6l12 12" />
      </svg>
      <span class="break-words">{status.error}</span>
    </span>
  );
};
