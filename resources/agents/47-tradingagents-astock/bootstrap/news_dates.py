"""Apply ABB's historical-news boundary fix to the pinned A-stock source."""
from pathlib import Path
import sys


def patch_news_dates(path: Path) -> None:
    source = path.read_text(encoding="utf-8")

    def replace(old: str, new: str) -> None:
        nonlocal source
        if source.count(old) != 1:
            raise ValueError(f"Unexpected A-stock checkout: {old[:80]!r}")
        source = source.replace(old, new, 1)

    replace(
        "def get_news(\n",
        '''_NEWS_TIMEZONE = timezone(timedelta(hours=8))


def _news_time(value):
    """Return a China-market publication date and its source timestamp."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    if len(value) == 10:
        return timestamp.date(), value
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=_NEWS_TIMEZONE)
    timestamp = timestamp.astimezone(_NEWS_TIMEZONE)
    return timestamp.date(), timestamp.isoformat(sep=" ", timespec="seconds")


def get_news(
''',
    )
    replace(
        '''        pub_time = art.get("time", "")
        try:
            pub_dt = datetime.strptime(pub_time[:10], "%Y-%m-%d")
            if pub_dt < start_dt or pub_dt > end_dt:
                continue
        except (ValueError, IndexError):
            pass
''',
        '''        published = _news_time(art.get("time"))
        if published is None or not start_dt.date() <= published[0] <= end_dt.date():
            continue
''',
    )
    replace(
        '        news_str += f"### {title} (source: {source})\\n"\n',
        '        news_str += f"### {title} (source: {source})\\nPublished: {published[1]}\\n"\n',
    )
    replace(
        '''            f"No news found for A-stock '{code}' "
            f"between {start_date} and {end_date}"
''',
        '''            f"No news found for A-stock '{code}' "
            f"between {start_date} and {end_date}. "
            "The available feed contains no articles with verified publication dates in this range."
''',
    )
    replace(
        '''    start_dt = datetime.strptime(curr_date, "%Y-%m-%d") - relativedelta(
        days=look_back_days
    )
''',
        '''    end_dt = datetime.strptime(curr_date, "%Y-%m-%d")
    start_dt = end_dt - relativedelta(days=look_back_days)
''',
    )
    replace(
        '        d_cls = r_cls.json()\n',
        '        r_cls.raise_for_status()\n        d_cls = r_cls.json()\n',
    )
    replace(
        '                    pub_time = datetime.fromtimestamp(int(ctime)).strftime("%Y-%m-%d %H:%M")\n',
        '                    pub_time = datetime.fromtimestamp(int(ctime), tz=_NEWS_TIMEZONE).isoformat()\n',
    )
    replace(
        '        d_em = r_em.json()\n',
        '        r_em.raise_for_status()\n        d_em = r_em.json()\n',
    )
    replace(
        '''    # Deduplicate by title
    seen: set[str] = set()
    unique: list[dict] = []
    for n in all_news:
        if n["title"] not in seen:
            seen.add(n["title"])
            unique.append(n)
''',
        '''    # Apply the requested historical interval before deduplication and limit.
    seen: set[str] = set()
    unique: list[dict] = []
    for n in all_news:
        published = _news_time(n.get("time"))
        if published is None or not start_dt.date() <= published[0] <= end_dt.date():
            continue
        if n["title"] not in seen:
            seen.add(n["title"])
            unique.append({**n, "published": published[1]})

    if not unique:
        return (
            f"No global news with verified publication dates from {start_date} to {curr_date}. "
            "The current feeds have no verified articles in the requested historical interval."
        )
''',
    )
    replace(
        '''        news_str += f"### {n['title']} (source: {n['source']})\\n"
''',
        '''        news_str += f"### {n['title']} (source: {n['source']})\\nPublished: {n['published']}\\n"
''',
    )
    # Parse before writing so a changed upstream checkout cannot produce a broken worker.
    compile(source, str(path), "exec")
    path.write_text(source, encoding="utf-8")


if __name__ == "__main__":
    patch_news_dates(Path(sys.argv[1]))
