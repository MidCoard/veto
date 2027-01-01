"""One-based browsing for the Trainer's server-owned collections."""
import re

SIZE = 6


def positive(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9][0-9]{0,14}", str(value)):
        raise ValueError("页码需要是正整数。")
    return int(value)


def substring(search, query, *, array=False, candidates=None):
    if not query:
        return "", ()
    parts = search if array else f"ARRAY[{search}]"
    grams = list(dict.fromkeys(query[i:i + 2] for i in range(min(64, max(1, len(query) - 1)))))
    indexed = f" AND search_grams({candidates or parts}) @> %s::text[]"
    if len(query) <= 2 and not candidates:
        return indexed, (grams,)
    # A long query only needs a subset of pairs to narrow candidates. Never
    # truncate the literal recheck or concatenate independent fields.
    exact = (f"EXISTS (SELECT 1 FROM unnest({search}) AS value WHERE strpos(value, %s) > 0)"
             if array else f"strpos({search}, %s) > 0")
    return indexed + " AND " + exact, (grams, query)


def ordered_rows(db, fields, source, args, order, total, start, size, match, values):
    """Seek from the nearer edge. Skip only ordering keys before fetching payloads."""
    take = min(size, total - start)
    if take <= 0:
        return []
    tail = total - start - take
    reverse = tail < start
    skip = min(start, tail)
    columns = order.split(", ")
    if reverse:
        order = ", ".join(c[:-5] if c.endswith(" DESC") else c + " DESC" for c in columns)
    descending = [c.endswith(" DESC") for c in columns]
    keys = ", ".join(c.removesuffix(" DESC") for c in columns)
    if match or skip and len(set(descending)) > 1:
        # A common term can match most rows. Sort just the narrow keys once,
        # and keep correlated projections outside the search.
        # Isolate candidate discovery from LIMIT. Otherwise PostgreSQL may walk
        # the ordinal index and rebuild grams on every row until a rare hit.
        if match:
            picked = f"WITH hits AS MATERIALIZED (SELECT {keys} {source}{match}) SELECT * FROM hits"
        else:
            picked = f"SELECT {keys} {source}"
        source += f" AND ({keys}) IN ({picked} ORDER BY {order} LIMIT %s OFFSET %s)"
        args = (*args, *args, *values, take, skip)
        skip = 0
    elif skip:
        op = "<=" if descending[0] != reverse else ">="
        source += f" AND ({keys}) {op} (SELECT {keys} {source} ORDER BY {order} LIMIT 1 OFFSET %s)"
        args = (*args, *args, skip)
        skip = 0
    rows = db.execute(f"SELECT {fields} {source} ORDER BY {order} LIMIT %s OFFSET %s",
                      (*args, take, skip)).fetchall()
    if reverse:
        rows.reverse()
    return rows


def selection_page(db, base, args, order, chosen):
    # Count strict predecessors of the selected key in the unfiltered collection.
    earlier, equal, values = [], [], []
    prefix = []
    for i, column in enumerate(order.split(", ")):
        field = column.removesuffix(" DESC")
        op = ">" if field != column else "<"
        value = chosen.pop(f"_sort{i}")
        earlier.append("(" + " AND ".join([*equal, f"{field} {op} %s"]) + ")")
        values.extend([*prefix, value])
        equal.append(f"{field} = %s")
        prefix.append(value)
    position = db.execute(f"SELECT count(*) AS n {base} AND ({' OR '.join(earlier)})",
                          (*args, *values)).fetchone()["n"]
    return position // SIZE + 1


def sql_page(db, params, *, source, key, search, order, fields, where="TRUE", args=(), project=dict, name=None, search_array=False,
             candidates=None):
    """Only callers supply the SQL fragments. All request values travel as parameters."""
    query = params.get("q", "")
    selected = params.get("selected", "")
    if not isinstance(query, str) or not isinstance(selected, str) or "\0" in query + selected:
        raise ValueError("搜索内容和选择项需要是文本。")
    query = query.strip().casefold()
    page = positive(params.get("page", 1))
    args = tuple(args)
    base = f"FROM {source} WHERE ({where})"
    match, search_args = substring(search, query, array=search_array, candidates=candidates)
    count = db.execute(f"SELECT count(*) AS n {base}", args).fetchone()["n"]
    total = db.execute(f"SELECT count(*) AS n {base}{match}", (*args, *search_args)).fetchone()["n"] if query else count
    page = min(page, max(1, (total + SIZE - 1) // SIZE))
    extra = f", {name} AS _label" if name else ""
    rows = ordered_rows(db, fields + extra, base, args, order, total, (page - 1) * SIZE, SIZE,
                        match, search_args)
    chosen = selected_page = None
    if selected:
        sort = ", ".join(f"{c.removesuffix(' DESC')} AS _sort{i}" for i, c in enumerate(order.split(", ")))
        chosen = db.execute(f"SELECT {fields}{extra}, {sort} {base} AND {key} = %s ORDER BY {order} LIMIT 1",
                            (*args, selected)).fetchone()
        if chosen:
            selected_page = selection_page(db, base, args, order, chosen)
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

    return dict(items=[render(row) for row in rows], count=count, total=total, page=page, size=SIZE,
                selected=render(chosen) if chosen else None, selectedPage=selected_page)
