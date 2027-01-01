"""One-based browsing for the Trainer's server-owned collections."""
import re

import page_cursor

SIZE = 6


def positive(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9][0-9]{0,14}", str(value)):
        raise ValueError("页码需要是正整数。")
    return int(value)


def substring(search, query, *, array=False, candidates=None):
    if not query:
        return "", (), ""
    parts = search if array else f"ARRAY[{search}]"
    grams = list(dict.fromkeys(query[i:i + 2] for i in range(min(64, max(1, len(query) - 1)))))
    indexed = f" AND search_grams({candidates or parts}) @> %s::text[]"
    # A long query only needs a subset of pairs to narrow candidates. Never
    # truncate the literal recheck or concatenate independent fields.
    exact = (f"EXISTS (SELECT 1 FROM unnest({search}) AS value WHERE strpos(value, %s) > 0)"
             if array else f"strpos({search}, %s) > 0")
    if len(query) <= 2 and not candidates:
        return indexed, (grams,), " AND " + exact
    return indexed + " AND " + exact, (grams, query), " AND " + exact


def ordered_rows(db, fields, base, args, columns, descending, page, size, count, total, position, search_filter, query):
    """All ordering components are non-null, unique together and point in the same direction."""
    start = (page - 1) * size
    take = min(size, total - start)
    if take <= 0:
        return []
    keys = ", ".join(columns)
    placeholders = ", ".join(["%s"] * len(columns))
    tail = total - start - take
    reverse = page < position.page if position else tail < start
    backwards = descending != reverse
    direction = " DESC" if backwards else " ASC"
    order = ", ".join(field + direction for field in columns)
    op = "<" if backwards else ">"
    match, values, exact = search_filter
    skip = min(start, tail)
    if position:
        anchor = position.last if page > position.page else position.first
        if page == position.page:
            op += "="
        base += f" AND ({keys}) {op} ({placeholders})"
        args = (*args, *anchor)
        skip = 0
        # Dense terms are faster to verify as the ordered index advances.
        # Sparse terms still need GIN to cross large gaps between matches.
        if match and total * 64 >= count:
            base += exact
            args = (*args, query)
            match = ""
    if match:
        # Isolate candidate discovery from LIMIT so a rare hit does not
        # rebuild search grams on each row of an ordered walk.
        rank = ", ".join(str(i + 1) + direction for i in range(len(columns)))
        picked = f"WITH hits AS MATERIALIZED (SELECT {keys} {base}{match}) SELECT * FROM hits"
        offset = " OFFSET %s" if skip else ""
        base += f" AND ({keys}) IN ({picked} ORDER BY {rank} LIMIT %s{offset})"
        args = (*args, *args, *values, take)
        if skip:
            args += (skip,)
    elif skip:
        # An explicit jump has no boundary yet. Skip only narrow index keys.
        base += f" AND ({keys}) {op}= (SELECT {keys} {base} ORDER BY {order} LIMIT 1 OFFSET %s)"
        args = (*args, *args, skip)
    rows = db.execute(f"SELECT {fields} {base} ORDER BY {order} LIMIT %s", (*args, take)).fetchall()
    if reverse:
        rows.reverse()
    return rows


def sql_page(db, params, *, source, key, search, order, fields, where="TRUE", args=(), project=dict,
             name=None, search_array=False, candidates=None, collection=None, size=SIZE, clamp=True, trim=True):
    """Only callers supply the SQL fragments. All request values travel as parameters."""
    query = params.get("q", "")
    selected = params.get("selected", "")
    if not isinstance(query, str) or not isinstance(selected, str) or "\0" in query + selected:
        raise ValueError("搜索内容和选择项需要是文本。")
    query = query.strip().casefold() if trim else query.casefold()
    page = positive(params.get("page", 1))
    args = tuple(args)
    base = f"FROM {source} WHERE ({where})"
    scope = page_cursor.scope_digest(db, collection or source, base, args, key, search, order, query, selected, size)
    position = page_cursor.resume(params.get("cursor", ""), scope, page)
    search_filter = substring(search, query, array=search_array, candidates=candidates)
    if position:
        count, total = position.count, position.total
    else:
        count = db.execute(f"SELECT count(*) AS n {base}", args).fetchone()["n"]
        match, values, _ = search_filter
        total = db.execute(f"SELECT count(*) AS n {base}{match}", (*args, *values)).fetchone()["n"] if query else count
    if clamp:
        page = min(page, max(1, (total + size - 1) // size))
    order_fields = order.split(", ")
    descending = order_fields[0].endswith(" DESC")
    if any(c.endswith(" DESC") != descending for c in order_fields):
        raise ValueError("分页排序方向不一致。")
    columns = [c.removesuffix(" DESC") for c in order_fields]
    sort = ", ".join(f"{c} AS _sort{i}" for i, c in enumerate(columns))
    projection = fields + (f", {name} AS _label" if name else "") + ", " + sort
    rows = ordered_rows(db, projection, base, args, columns, descending, page, size, count, total, position,
                        search_filter, query)

    def boundary(row):
        return tuple(row.pop(f"_sort{i}") for i in range(len(columns)))

    chosen = selected_page = None
    if selected:
        chosen = db.execute(f"SELECT {projection} {base} AND {key} = %s ORDER BY {order} LIMIT 1",
                            (*args, selected)).fetchone()
        if chosen:
            anchor = boundary(chosen)
            if position and position.selected_page:
                selected_page = position.selected_page
            else:
                op = ">" if descending else "<"
                placeholders = ", ".join(["%s"] * len(columns))
                rank = db.execute(f"SELECT count(*) AS n {base} AND ({', '.join(columns)}) {op} ({placeholders})",
                                  (*args, *anchor)).fetchone()["n"]
                selected_page = rank // size + 1
    boundaries = [boundary(row) for row in rows]
    cursor = None
    if boundaries and total > size:
        cursor = page_cursor.remember(page_cursor.Position(scope, page, boundaries[0], boundaries[-1],
                                                          count, total, selected_page))
    duplicates = set()
    if name:
        labels = [row["_label"] for row in rows]
        if chosen:
            labels.append(chosen["_label"])
        if labels:
            duplicates = {row["label"] for row in db.execute(
                f"""SELECT label FROM unnest(%s::text[]) AS labels(label)
                    WHERE EXISTS (SELECT 1 {base} AND {name} = labels.label OFFSET 1)""",
                (list(set(labels)), *args))}

    def render(row):
        duplicate = row.pop("_label", None) in duplicates
        result = project(row)
        if duplicate:
            result["duplicateName"] = True
        return result

    return dict(items=[render(row) for row in rows], count=count, total=total, page=page, size=size, cursor=cursor,
                selected=render(chosen) if chosen else None, selectedPage=selected_page)
