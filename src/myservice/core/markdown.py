"""Small helpers to turn records into Markdown, which agents and people both read well."""
import datetime


def cell(value) -> str:
    if value is None:
        return ""
    return str(value).replace("|", "\\|").replace("\n", " ").strip()


def table(rows: list, columns: list, heading: str | None = None, empty: str = "Nothing found.") -> str:
    """rows: dicts; columns: [(key, header), ...]."""
    out = [f"## {heading}", ""] if heading else []
    if not rows:
        return "\n".join(out + [empty])
    out.append("| " + " | ".join(h for _, h in columns) + " |")
    out.append("|" + "|".join("---" for _ in columns) + "|")
    for r in rows:
        out.append("| " + " | ".join(cell(r.get(k)) for k, _ in columns) + " |")
    return "\n".join(out)


def record(row: dict, fields: list, heading: str | None = None, body_key: str | None = None) -> str:
    """One record: a heading, `- **Field:** value` lines, then an optional long body."""
    out = [f"# {heading}", ""] if heading else []
    for key, label in fields:
        if row.get(key) not in (None, ""):
            out.append(f"- **{label}:** {cell(row.get(key))}")
    if body_key and row.get(body_key):
        out += ["", str(row[body_key]).strip()]
    return "\n".join(out)


def when(epoch) -> str:
    """Epoch seconds (or milliseconds) as local 'YYYY-MM-DD HH:MM'."""
    if epoch in (None, ""):
        return ""
    epoch = float(epoch)
    if epoch > 1e11:
        epoch /= 1000
    return datetime.datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M")
