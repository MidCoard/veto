"""Bounded report aggregates maintained under the report transaction lock."""

from report_store import CASE_SOURCE

BLOCK_SIZE = 512
DETAIL_FILTERS = ("missed", "extra", "invalid", "duplicate", "incomplete")
CHANGE_FILTERS = ("gained", "lost")
SUMMARY = ("matched", "compared", "hit", "calls", "expected", "passed", "automatic_passed", "overridden")


def build_blocks(db, filename, block=None):
    scope, args = "", (filename,)
    if block is not None:
        scope = " AND item.number BETWEEN %s AND %s"
        args += (block * BLOCK_SIZE + 1, (block + 1) * BLOCK_SIZE)
    db.execute(f"""
        INSERT INTO report_blocks (filename, block, matched, compared, hit, calls, expected,
            passed, automatic_passed, overridden, different_verdict,
            failed, missed, extra, invalid, duplicate, incomplete)
        SELECT item.filename, (item.number - 1) / {BLOCK_SIZE},
               count(*) FILTER (WHERE item.matched),
               count(*) FILTER (WHERE item.compared),
               coalesce(sum(item.hit) FILTER (WHERE item.compared), 0),
               coalesce(sum(item.calls) FILTER (WHERE item.compared), 0),
               coalesce(sum(item.expected) FILTER (WHERE item.compared), 0),
               count(*) FILTER (WHERE effective.passed),
               count(*) FILTER (WHERE automatic.automatic_passed),
               count(*) FILTER (WHERE effective.passed <> automatic.automatic_passed),
               bool_or(effective.passed <> automatic.automatic_passed OR item.matched AND NOT automatic.automatic_passed),
               array_agg(item.number ORDER BY item.number) FILTER (WHERE NOT effective.passed),
               array_agg(item.number ORDER BY item.number) FILTER (WHERE item.compared AND item.hit < item.expected),
               array_agg(item.number ORDER BY item.number) FILTER (WHERE item.extra > 0),
               array_agg(item.number ORDER BY item.number) FILTER (WHERE item.invalid > 0),
               array_agg(item.number ORDER BY item.number) FILTER (WHERE item.duplicate > 0),
               array_agg(item.number ORDER BY item.number) FILTER (WHERE NOT item.completed)
        {CASE_SOURCE}
        WHERE item.filename = %s {scope}
        GROUP BY item.filename, (item.number - 1) / {BLOCK_SIZE}
    """, args)


def review_changed(db, report_id, number):
    block = (number - 1) // BLOCK_SIZE
    changed = db.execute("""
        DELETE FROM report_blocks USING report_files AS file
        WHERE report_blocks.filename = file.filename AND file.report_id = %s AND block = %s
        RETURNING report_blocks.filename
    """, (report_id, block)).fetchall()
    for row in changed:
        build_blocks(db, row["filename"], block)


def filter_counts(names):
    return ", ".join(f"coalesce(sum(cardinality({key})), 0) AS {key}" for key in names)


def totals(db, filename, rows, *, text_judge=False):
    if rows and not db.execute("SELECT 1 FROM report_blocks WHERE filename = %s LIMIT 1", (filename,)).fetchone():
        build_blocks(db, filename)
    names = ("failed",) if text_judge else ("failed", *DETAIL_FILTERS)
    sums = ", ".join(f"coalesce(sum({key}), 0)::bigint AS {key}" for key in SUMMARY)
    summary = db.execute(f"""
        SELECT {sums}, coalesce(bool_or(different_verdict), false) AS "differentVerdict", {filter_counts(names)}
        FROM report_blocks WHERE filename = %s
    """, (filename,)).fetchone()
    summary["automaticPassed"] = summary.pop("automatic_passed")
    return summary, {"all": rows, **{key: summary.pop(key) for key in names}}


def changes(db, filename, baseline):
    # Comparisons use original matches. Manual decisions only affect report_blocks.
    if not db.execute("SELECT 1 FROM report_changes WHERE filename = %s AND baseline = %s LIMIT 1",
                      (filename, baseline)).fetchone():
        db.execute("DELETE FROM report_changes WHERE filename = %s", (filename,))
        db.execute(f"""
            INSERT INTO report_changes (filename, baseline, block, gained, lost, different_targets)
            SELECT item.filename, base.filename, (item.number - 1) / {BLOCK_SIZE},
                   array_agg(item.number ORDER BY item.number) FILTER (WHERE item.matched AND NOT base.matched),
                   array_agg(item.number ORDER BY item.number) FILTER (WHERE NOT item.matched AND base.matched),
                   bool_or(item.expected <> base.expected)
            FROM report_cases AS item JOIN report_cases AS base USING (number)
            WHERE item.filename = %s AND base.filename = %s
            GROUP BY item.filename, base.filename, (item.number - 1) / {BLOCK_SIZE}
        """, (filename, baseline))
    return db.execute(f"""
        SELECT {filter_counts(CHANGE_FILTERS)}, bool_or(different_targets) AS different_targets
        FROM report_changes WHERE filename = %s
    """, (filename,)).fetchone()


def filtered_numbers(db, filename, name, start, size):
    if name not in ("failed", *DETAIL_FILTERS, *CHANGE_FILTERS):
        raise ValueError("评测明细筛选条件无效。")
    table = "report_changes" if name in CHANGE_FILTERS else "report_blocks"
    # Prefix counts locate the exact array slices even across large gaps in sparse results.
    rows = db.execute(f"""
        SELECT ids[greatest(1, %s - first_index + 1):%s - first_index] AS numbers
        FROM (
            SELECT block, {name} AS ids,
                   sum(cardinality({name})) OVER (ORDER BY block) - cardinality({name}) AS first_index
            FROM {table} WHERE filename = %s AND {name} IS NOT NULL
        ) blocks
        WHERE first_index < %s AND first_index + cardinality(ids) > %s ORDER BY block
    """, (start, start + size, filename, start + size, start))
    return [number for row in rows for number in row["numbers"]]
