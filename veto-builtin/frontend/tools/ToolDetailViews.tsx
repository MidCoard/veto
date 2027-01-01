import { Vue, component, Disclosure } from './runtime';
import { toolFieldLabel, toolValueLabel } from './toolLabels';

import { useI18n } from './runtime';
import { ExpandableText, previewRegion, TEXT_PREVIEW_CHARACTERS } from './ExpandableText';

const surface = 'rounded-lg border border-rule bg-panel p-3 text-xs space-y-2 max-h-80 overflow-auto';
const pre = 'whitespace-pre-wrap break-words font-mono text-xs';

export function ResultText({ text }: { text: string }) {
  return <ExpandableText text={text} className={`${surface} ${pre} text-dim`} />;
}

/** Only HTTP(S) results become links; tool output remains untrusted text. */
export const SourceLink = component(
  (props: { url: string; children?: import('vue').VNodeChild }, { slots }) => {
    return () => {
      const { url } = props;
      const children = slots.default?.();

      let safe = false;
      try {
        const parsed = new URL(url);
        safe = ['http:', 'https:'].includes(parsed.protocol) && !parsed.username && !parsed.password;
      } catch {
        /* Invalid destinations remain visible as text. */
      }
      return safe ? (
        <a class="text-accent break-all hover:underline" href={url} target="_blank" rel="noopener noreferrer">
          {children ?? url}
        </a>
      ) : (
        <span class="break-all">{children ?? url}</span>
      );
    };
  },
  { name: 'SourceLink', props: ['url'], inheritAttrs: false },
);

function LegacyWebFetchResult({ text }: { text: string }) {
  const match = /^\[(\d{3})\] (\S+)\r?\n\r?\n([\s\S]*)$/.exec(text);
  if (!match) return <ResultText text={text} />;
  return (
    <div {...previewRegion()} class={surface}>
      <div class="flex gap-2">
        <span class="font-mono">{match[1]}</span>
        <SourceLink url={match[2]} />
      </div>
      <ExpandableText embedded={true} text={match[3]} className={pre} />
    </div>
  );
}

export function WebSearchResult({ text }: { text: string }) {
  const { t } = useI18n();
  if (text.length > TEXT_PREVIEW_CHARACTERS) return <ResultText text={text} />;
  if (text === '(no results)') return <p class="text-xs text-dim">{t('tool.noResults')}</p>;
  const header = /^Found (\d+) results:\r?\n\r?\n/.exec(text);
  const sourceAt = text.lastIndexOf('\nSources:\n');
  if (!header || sourceAt < 0) return <ResultText text={text} />;
  const body = text.slice(header[0].length, sourceAt);
  const matches = [...body.matchAll(/^(\d+)\. (.+)\n   (\S+)\n([\s\S]*?)(?=^\d+\. |$(?![\s\S]))/gm)];
  if (matches.length !== Number(header[1]) || matches.map((m) => m[0]).join('') !== body)
    return <ResultText text={text} />;
  return (
    <div {...previewRegion()} class={surface}>
      <p class="text-dim">{t('tool.resultCount', { count: matches.length })}</p>
      <ol class="space-y-3">
        {matches.map((m, index) => (
          <li key={index}>
            <SourceLink url={m[3]}>
              {() => (
                <>
                  {m[1]}. {m[2]}
                </>
              )}
            </SourceLink>
            <div class="text-dim break-all">{m[3]}</div>
            <p class="whitespace-pre-wrap">{m[4].trim()}</p>
          </li>
        ))}
      </ol>
      <Disclosure summary={t('tool.rawResult')}>
        <ExpandableText embedded={true} text={text} className={pre} />
      </Disclosure>
    </div>
  );
}

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

interface WebReadEvidence {
  url: string;
  section: string;
  quote: string;
}

function webReadEvidence(value: unknown): value is WebReadEvidence {
  return (
    object(value) &&
    typeof value.url === 'string' &&
    typeof value.section === 'string' &&
    typeof value.quote === 'string'
  );
}

export function WebFetchResult({ text }: { text: string }) {
  const { t } = useI18n();
  if (text.length > TEXT_PREVIEW_CHARACTERS) return <ResultText text={text} />;
  let value: unknown;
  try {
    value = JSON.parse(text);
    if (
      object(value) &&
      value.status === 'success' &&
      value.format === 'json' &&
      typeof value.content === 'string'
    ) {
      value = JSON.parse(value.content);
    }
  } catch {
    return <LegacyWebFetchResult text={text} />;
  }
  if (
    !object(value) ||
    !['complete', 'partial', 'not_found'].includes(String(value.outcome)) ||
    typeof value.answer !== 'string' ||
    !Array.isArray(value.evidence) ||
    !value.evidence.every(webReadEvidence) ||
    !Array.isArray(value.limitations) ||
    !value.limitations.every((item): item is string => typeof item === 'string')
  ) {
    return <ResultText text={text} />;
  }
  const outcome = value.outcome as 'complete' | 'partial' | 'not_found';
  return (
    <div {...previewRegion()} class={surface}>
      <span class="inline-block rounded border border-rule px-2 py-0.5 text-dim">
        {t(`tool.webRead.${outcome}`)}
      </span>
      <p class="whitespace-pre-wrap break-words text-paper">{value.answer}</p>
      {value.evidence.length > 0 && (
        <section class="space-y-2">
          <h4 class="text-dim">{t('tool.webRead.evidence')}</h4>
          {value.evidence.map((item, index) => (
            <figure key={index} class="space-y-1">
              <figcaption>
                <SourceLink url={item.url}>{() => item.section || item.url}</SourceLink>
                <div class="text-dim break-all">{item.url}</div>
              </figcaption>
              <blockquote class="border-l-2 border-accent/40 pl-3 whitespace-pre-wrap break-words">
                {item.quote}
              </blockquote>
            </figure>
          ))}
        </section>
      )}
      {value.limitations.length > 0 && (
        <section>
          <h4 class="text-dim">{t('tool.webRead.limitations')}</h4>
          <ul class="list-disc pl-4 space-y-1">
            {value.limitations.map((item, index) => (
              <li class="whitespace-pre-wrap break-words" key={index}>
                {item}
              </li>
            ))}
          </ul>
        </section>
      )}
      <Disclosure summary={t('tool.rawResult')}>
        <ExpandableText embedded={true} text={text} className={pre} />
      </Disclosure>
    </div>
  );
}

export function Fields({ values, literal = false }: { values: Record<string, unknown>; literal?: boolean }) {
  const { t } = useI18n();
  const text = JSON.stringify(values, null, 2);
  if (text.length > TEXT_PREVIEW_CHARACTERS) return <ResultText text={text} />;
  return (
    <dl class="space-y-2">
      {Object.entries(values).map(([key, value]) => (
        <div key={key}>
          <dt class="font-mono text-dim">{literal ? key : toolFieldLabel(t, key)}</dt>
          <dd class="whitespace-pre-wrap break-words text-paper">
            {value === null ? (
              '—'
            ) : typeof value === 'boolean' ? (
              t(value ? 'tool.yes' : 'tool.no')
            ) : Array.isArray(value) ? (
              <ul class="space-y-1">
                {value.map((item, index) => (
                  <li key={index}>{object(item) ? <Fields values={item} literal={literal} /> : String(item)}</li>
                ))}
              </ul>
            ) : object(value) ? (
              <Fields values={value} literal={literal} />
            ) : literal ? (
              String(value)
            ) : (
              toolValueLabel(t, key, String(value))
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** JSON output is validated before selecting a semantic view; malformed bodies stay readable. */
export function StructuredToolResult({ toolName, text }: { toolName: string; text: string }) {
  const { t } = useI18n();
  if (text.length > TEXT_PREVIEW_CHARACTERS) return <ResultText text={text} />;
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return <ResultText text={text} />;
  }
  if (!object(value)) return <ResultText text={text} />;
  if (toolName === 'find_files') {
    if (
      typeof value.base !== 'string' ||
      typeof value.pattern !== 'string' ||
      !Array.isArray(value.matches) ||
      !value.matches.every((v) => typeof v === 'string')
    )
      return <ResultText text={text} />;
    const { matches, ...metadata } = value;
    return (
      <div {...previewRegion()} class={surface}>
        <Fields values={metadata} />
        <p class="text-dim">{t('tool.resultCount', { count: matches.length })}</p>
        <ul class="font-mono space-y-1">
          {matches.map((path, i) => (
            <li class="break-all" key={i}>
              {path}
            </li>
          ))}
        </ul>
      </div>
    );
  }
  return (
    <div {...previewRegion()} class={surface}>
      <Fields values={value} />
    </div>
  );
}

export function DetailCallCard({
  toolName,
  args,
}: {
  toolName: string;
  args: Record<string, unknown> | undefined;
}) {
  const { t } = useI18n();
  return (
    <div {...previewRegion()} class={surface}>
      <div class="font-mono text-accent">{toolName}</div>
      {args && Object.keys(args).length > 0 ? (
        <Fields values={args} />
      ) : (
        <p class="text-dim">{t('tool.noParameters')}</p>
      )}
    </div>
  );
}
