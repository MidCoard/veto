"""One-based browsing for the Trainer's server-owned collections."""
import re

SIZE = 6


def positive(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9][0-9]{0,14}", str(value)):
        raise ValueError("页码需要是正整数。")
    return int(value)


def sql_page(db, params, *, source, key, search, order, fields, where="TRUE", args=(), project=dict, name=None, search_array=False):
    """Only callers supply the SQL fragments. All request values travel as parameters."""
    query = params.get("q", "")
    selected = params.get("selected", "")
    if not isinstance(query, str) or not isinstance(selected, str) or "\0" in query + selected:
        raise ValueError("搜索内容和选择项需要是文本。")
    query = query.strip().casefold()
    page = positive(params.get("page", 1))
    args = tuple(args)
    base = f"FROM {source} WHERE ({where})"
    predicate = (f"EXISTS (SELECT 1 FROM unnest({search}) AS value WHERE strpos(value, %s) > 0)"
                 if search_array else f"strpos({search}, %s) > 0")
    match = " AND " + predicate if query else ""
    values = (*args, query) if query else args
    count = db.execute(f"SELECT count(*) AS n {base}", args).fetchone()["n"]
    total = db.execute(f"SELECT count(*) AS n {base}{match}", values).fetchone()["n"] if query else count
    page = min(page, max(1, (total + SIZE - 1) // SIZE))
    extra = f", {name} AS _label" if name else ""
    rows = db.execute(f"SELECT {fields}{extra} {base}{match} ORDER BY {order} LIMIT %s OFFSET %s",
                      (*values, SIZE, (page - 1) * SIZE)).fetchall()
    chosen = selected_page = None
    if selected:
        chosen = db.execute(f"SELECT {fields}{extra} {base} AND {key} = %s LIMIT 1", (*args, selected)).fetchone()
        if chosen:
            pos = db.execute(f"""SELECT position FROM (
                SELECT {key} AS identity, row_number() OVER (ORDER BY {order}) AS position {base}
            ) ranked WHERE identity = %s LIMIT 1""", (*args, selected)).fetchone()["position"]
            selected_page = (pos - 1) // SIZE + 1
    duplicates = set()
    if name:
        labels = [row["_label"] for row in rows]
        if chosen:
            labels.append(chosen["_label"])
        if labels:
            duplicates = {row["label"] for row in db.execute(
                f"SELECT {name} AS label {base} AND {name} = ANY(%s) GROUP BY {name} HAVING count(*) > 1",
                (*args, labels))}

    def render(row):
        duplicate = row.pop("_label", None) in duplicates
        result = project(row)
        if duplicate:
            result["duplicateName"] = True
        return result

    return dict(items=[render(row) for row in rows], count=count, total=total, page=page, size=SIZE,
                selected=render(chosen) if chosen else None, selectedPage=selected_page)
