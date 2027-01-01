type FixtureRow = {
  matched: boolean; compared?: boolean; passed: boolean; automaticPassed: boolean;
  hit: number; calls: number; expected: number; extra: number; duplicate: number; invalid: number; completed: boolean;
};

function summary(cases: readonly FixtureRow[]) {
  const result = {matched: 0, compared: 0, hit: 0, calls: 0, expected: 0, passed: 0,
    automaticPassed: 0, overridden: 0, differentVerdict: false};
  for (const row of cases) {
    result.matched += Number(row.matched);
    result.passed += Number(row.passed);
    result.automaticPassed += Number(row.automaticPassed);
    result.overridden += Number(row.passed !== row.automaticPassed);
    result.differentVerdict ||= row.passed !== row.automaticPassed || (row.matched && !row.automaticPassed);
    if (row.compared !== false) {
      result.compared++;
      result.hit += row.hit;
      result.calls += row.calls;
      result.expected += row.expected;
    }
  }
  return result;
}

export function selectionReportResponse(saved: object, url: string,
  {baseline, issue = ''}: {baseline?: readonly FixtureRow[]; issue?: string} = {}) {
  const {cases = [], ...report} = saved as {cases?: FixtureRow[]; status: string; plan?: {judge: {kind: string}}};
  if (report.status !== 'completed') return report;
  const query = new URL(url, 'http://localhost').searchParams;
  const rowNumber = query.get('row');
  const filter = query.get('filter') ?? 'all';
  const size = Number(query.get('size') ?? 10);
  const text = ['exact', 'contains', 'json'].includes(report.plan?.judge.kind ?? '');
  const filters: Record<string, number> = {};
  const matching = cases.flatMap((row, index) => {
    const number = index + 1;
    const flags: Record<string, boolean> = {all: true, failed: !row.passed};
    if (!text) Object.assign(flags, {missed: row.compared !== false && row.hit < row.expected, extra: row.extra > 0,
      invalid: row.invalid > 0, duplicate: row.duplicate > 0, incomplete: !row.completed});
    if (baseline && !issue) Object.assign(flags, {
      gained: row.matched && !baseline[index].matched, lost: !row.matched && baseline[index].matched,
    });
    for (const [id, value] of Object.entries(flags)) filters[id] = (filters[id] ?? 0) + Number(value);
    return (rowNumber ? /^\d+$/.test(rowNumber) && Number(rowNumber) === number : flags[filter]) ? [{...row, number}] : [];
  });
  const page = Math.min(Number(query.get('page') ?? 1), Math.max(1, Math.ceil(matching.length / size)));
  return {...report, cases: matching.slice((page - 1) * size, page * size), page, size, filters,
    total: matching.length, rows: cases.length, summary: summary(cases),
    ...(issue || baseline ? {comparison: {issue, summary: !issue && baseline ? summary(baseline) : undefined}} : {})};
}
