"""PostgreSQL projections of managed manifests and immutable JSONL shards."""
import hashlib
import json
import re
import struct
from collections import Counter

import page_cursor
from paging import sql_page


DATASET_FIELDS = "id, name, format, revision, archived"


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def sort_key(name):
    # Each component preserves the comparison of the old Unicode casefolded
    # natural order. The slash sorts before a continuation of a text component.
    parts = []
    for position, part in enumerate(re.split(r"([0-9]+)", name.casefold())):
        if position % 2:
            number = part.lstrip("0") or "0"
            parts.append(f"1{len(number):010d}{number}")
        else:
            parts.append("0" + part.encode().hex() + "/")
    return "".join(parts)


def stage(db, path, identifier, meta, splits, max_record, signature):
    version = digest(meta)
    previous = db.execute("SELECT manifest_digest FROM managed_datasets WHERE id = %s", (identifier,)).fetchone()
    if previous and previous["manifest_digest"] == version:
        return

    counts = dict.fromkeys(splits, 0)
    disabled = 0
    for item in meta["files"].values():
        if item["enabled"]:
            counts[item["split"]] += item["records"]
        else:
            disabled += item["records"]
    name = meta["name"]
    db.execute("""
        INSERT INTO managed_datasets
            (id, name, search_text, sort_key, format, revision, archived, counts, disabled, manifest_digest)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
        ON CONFLICT (id) DO UPDATE SET
            name = excluded.name, search_text = excluded.search_text, sort_key = excluded.sort_key,
            format = excluded.format, revision = excluded.revision, archived = excluded.archived,
            counts = excluded.counts, disabled = excluded.disabled, manifest_digest = excluded.manifest_digest
        """, (identifier, name, name.casefold(), sort_key(name), meta["format"], meta["revision"],
              meta.get("archived", False), json.dumps(counts), disabled, version))

    db.execute("DELETE FROM managed_ranges WHERE dataset = %s", (identifier,))
    page_cursor.changed(db, "managed_datasets")
    current = meta["files"]
    previous_files = {row["id"]: row for row in db.execute("""
        SELECT id, ordinal, filename, name, split, enabled, records, bytes
        FROM managed_files WHERE dataset = %s
        """, (identifier,))}
    removed = previous_files.keys() - current.keys()
    if removed:
        db.execute("DELETE FROM managed_files WHERE dataset = %s AND id = ANY(%s)", (identifier, sorted(removed)))

    functions = {tool["function"]["name"]: tool["function"] for tool in meta.get("tools", [])}
    for ordinal, (file_id, item) in enumerate(current.items()):
        prior = previous_files.get(file_id)
        new_content = prior is None or prior["filename"] != item["file"]
        if new_content and prior:
            db.execute("DELETE FROM managed_files WHERE dataset = %s AND id = %s", (identifier, file_id))
        if new_content or prior != dict(id=file_id, ordinal=ordinal, filename=item["file"], name=item["name"],
                                       split=item["split"], enabled=item["enabled"], records=item["records"],
                                       bytes=item["bytes"]):
            db.execute("""
                INSERT INTO managed_files
                    (dataset, id, ordinal, filename, name, search_text, split, enabled, records, bytes)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (dataset, id) DO UPDATE SET
                    ordinal = excluded.ordinal, name = excluded.name, search_text = excluded.search_text,
                    split = excluded.split, enabled = excluded.enabled, records = excluded.records,
                    bytes = excluded.bytes
                """, (identifier, file_id, ordinal, item["file"], item["name"], item["name"].casefold(),
                      item["split"], item["enabled"], item["records"], item["bytes"]))
        if new_content:
            index_shard(db, path / "files", identifier, file_id, item, max_record,
                        functions if meta["format"] == "native_tools" else None)

    db.execute("DELETE FROM managed_tools WHERE dataset = %s", (identifier,))
    references = {}
    if functions:
        references = {row["name"]: row["count"] for row in db.execute("""
            SELECT name, sum(count)::bigint AS count FROM managed_file_tools
            WHERE dataset = %s GROUP BY name
            """, (identifier,))}
        if references.keys() - functions.keys():
            raise ValueError("样本引用了不存在的工具。")
        with db.cursor().copy("""
            COPY managed_tools (dataset, name, search_text, signature, definition, count) FROM STDIN
            """) as rows:
            for tool in meta["tools"]:
                function = tool["function"]
                name = function["name"]
                rows.write_row((identifier, name, name.casefold(), signature(function),
                                json.dumps(tool, ensure_ascii=True), references.get(name, 0)))
    db.execute("UPDATE managed_datasets SET tool_references = %s WHERE id = %s",
               (sum(references.values()), identifier))


FILE_BLOCK = 256


def sample_location(db, identifier, split, number):
    args = (identifier, split)
    if not db.execute("SELECT 1 FROM managed_ranges WHERE dataset = %s AND split = %s LIMIT 1", args).fetchone():
        db.execute(f"""
            INSERT INTO managed_ranges (dataset, split, last_row, block, records, split_bytes)
            SELECT dataset, split, sum(records) OVER (ORDER BY block), block, records, sum(bytes) OVER ()
            FROM (
                SELECT dataset, split, ordinal / {FILE_BLOCK} AS block, sum(records) AS records, sum(bytes) AS bytes
                FROM managed_files WHERE dataset = %s AND split = %s AND enabled
                GROUP BY dataset, split, ordinal / {FILE_BLOCK}
            ) groups
            ON CONFLICT DO NOTHING
        """, args)
    group = db.execute("""
        SELECT block, last_row - records AS preceding, split_bytes
        FROM managed_ranges WHERE dataset = %s AND split = %s AND last_row >= %s
        ORDER BY last_row LIMIT 1
    """, (*args, number)).fetchone()
    if not group:
        return None
    first = group["block"] * FILE_BLOCK
    offset = number - group["preceding"]
    return db.execute("""
        SELECT id, records + %s - last_row - 1 AS idx, %s::bigint AS size FROM (
            SELECT id, records, sum(records) OVER (ORDER BY ordinal, id) AS last_row
            FROM managed_files WHERE dataset = %s AND split = %s AND enabled AND ordinal >= %s AND ordinal < %s
        ) files WHERE last_row >= %s ORDER BY last_row LIMIT 1
    """, (offset, group["split_bytes"], *args, first, first + FILE_BLOCK, offset)).fetchone()


def index_shard(db, directory, identifier, file_id, item, max_record, functions):
    filename = item["file"]
    if not re.fullmatch(r"[0-9a-f]{32}\.jsonl", filename):
        raise ValueError("数据文件路径无效。")
    shard = directory / filename
    if (directory.is_symlink() or directory.is_junction() or shard.is_symlink() or shard.is_junction()
            or shard.stat().st_size != item["bytes"]):
        raise ValueError("数据文件路径无效或内容已变化。")
    references = Counter()
    offset = count = 0
    offsets = bytearray()
    with shard.open("rb") as source:
        while raw := source.readline(max_record + 2):
            if len(raw) > max_record + 1:
                raise ValueError("单条样本超过 1 MB。")
            if raw.strip():
                if functions is not None:
                    names = json.loads(raw).get("tool_refs", [])
                    if any(name not in functions for name in names):
                        raise ValueError("样本引用了不存在的工具。")
                    references.update(names)
                offsets.extend(struct.pack(">II", offset, len(raw)))
                count += 1
            offset += len(raw)
    if count != item["records"] or offset != item["bytes"]:
        raise ValueError("数据文件内容已变化，请刷新后重试。")
    db.execute("INSERT INTO managed_offsets (dataset, file_id, offsets) VALUES (%s, %s, %s)",
               (identifier, file_id, bytes(offsets)))
    if references:
        with db.cursor().copy("COPY managed_file_tools (dataset, file_id, name, count) FROM STDIN") as rows:
            for name, count in references.items():
                rows.write_row((identifier, file_id, name, count))


def evaluation_menu_rows(db, extra):
    version = digest(extra)
    stored = db.execute("SELECT digest FROM reference_dataset_version WHERE active").fetchone()
    if stored and stored["digest"] == version:
        return
    db.execute("DELETE FROM reference_dataset_menu")
    page_cursor.changed(db, "managed_datasets")
    with db.cursor().copy("""
        COPY reference_dataset_menu (id, name, search_text, sort_key, format, revision, counts) FROM STDIN
        """) as rows:
        for item in extra:
            name, identifier = item["name"], item["id"]
            rows.write_row((identifier, name, name.casefold(), sort_key(name), item["format"],
                            item["revision"], json.dumps(item["counts"])))
    db.execute("""
        INSERT INTO reference_dataset_version (active, digest) VALUES (TRUE, %s)
        ON CONFLICT (active) DO UPDATE SET digest = excluded.digest
        """, (version,))


def menu(db, params, extra):
    evaluation = params.get("kind") == "evaluationDatasets"
    if evaluation:
        evaluation_menu_rows(db, extra)
        source = """(
            SELECT id, name, format, revision, archived, counts, search_text, sort_key, 0 AS origin
            FROM managed_datasets WHERE NOT archived
            UNION ALL
            SELECT id, name, format, revision, NULL, counts, search_text, sort_key, 1 AS origin
            FROM reference_dataset_menu
        ) AS datasets"""
        fields = DATASET_FIELDS + ", counts"
        order = 'sort_key COLLATE "C", id, origin'

        def project(row):
            return {key: value for key, value in row.items() if key != "archived" or value is not None}

        page = sql_page(db, params, source=source, collection="managed_datasets", key="id", search="ARRAY[search_text, id]", search_array=True, order=order,
                        fields=fields, project=project, name="name")
        default = db.execute(f"""
            SELECT {fields} FROM {source}
            ORDER BY (counts = '{{"train":0,"validation":0,"test":0}}'::jsonb), {order}
            LIMIT 1
            """).fetchone()
        page["defaultDataset"] = project(default) if default else None
        return page

    return sql_page(db, params, source="managed_datasets", key="id", search="ARRAY[search_text, id]", search_array=True,
                    order="sort_key, id", fields=DATASET_FIELDS, where="archived = %s",
                    args=(params.get("archived") == "true",), name="name")


def tool_page(db, identifier, payload, mode):
    order = 'search_text, name COLLATE "C"'
    if mode == "references":
        return sql_page(db, payload, source="managed_tools", collection="managed_datasets", key="name",
                        search="search_text", order=order,
                        fields="name AS value, name AS label", where="dataset = %s AND NOT name = ANY(%s)",
                        args=(identifier, payload.get("exclude", [])))
    return sql_page(db, payload, source="managed_tools", collection="managed_datasets", key="signature",
                    search="search_text",
                    order=order, fields="signature, definition, count", where="dataset = %s", args=(identifier,),
                    project=lambda row: dict(signature=row["signature"], function=json.loads(row["definition"])["function"],
                                             count=row["count"]))
