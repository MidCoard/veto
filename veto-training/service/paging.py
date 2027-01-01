"""One-based browsing for the Trainer's server-owned collections."""
import re

SIZE = 6


def positive(value):
    if isinstance(value, bool) or not re.fullmatch(r"[1-9][0-9]{0,14}", str(value)):
        raise ValueError("页码需要是正整数。")
    return int(value)


def paginate(items, payload, *, key, search, project=lambda item: item):
    query = payload.get("q", "")
    selected = payload.get("selected", "")
    if not isinstance(query, str) or not isinstance(selected, str):
        raise ValueError("搜索内容和选择项需要是文本。")
    query = query.strip().casefold()
    page = positive(payload.get("page", 1))
    count = len(items)
    selected_item, selected_page = None, None
    if selected:
        for index, item in enumerate(items):
            if key(item) == selected:
                selected_item = item
                selected_page = index // SIZE + 1
                break
    if query:
        items = [item for item in items if any(query in str(value).casefold()
                                             for value in search(item) if value is not None)]
    total = len(items)
    page = min(page, max(1, (total + SIZE - 1) // SIZE))
    start = (page - 1) * SIZE
    return dict(items=[project(item) for item in items[start:start + SIZE]],
                total=total, count=count, page=page, size=SIZE,
                selected=project(selected_item) if selected_item is not None else None,
                selectedPage=selected_page)
