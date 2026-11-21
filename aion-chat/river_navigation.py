"""从本地《河》手稿提取卷目与回声索引，不复制正文。"""
import argparse
import asyncio
import json
import os
import re
import tempfile
from pathlib import Path


CHAPTER_KEY = r"(?:RAW-\d+|\d+|DIGEST)-RIVER-\d+"
VOLUME = re.compile(r"^#\s+(第[^｜]+卷｜.+)$")
HEADING = re.compile(rf"^##\s+({CHAPTER_KEY})\s*[｜|]", re.I)
ECHO = re.compile(rf"^\s*-\s+\[\[[^#\]\n]+#({CHAPTER_KEY})\s*[｜|]\s*(.+?)\]\]\s*$", re.I)


def extract_navigation(book: str, echo: str) -> dict:
    volumes = []
    seen = set()
    for line in book.splitlines():
        if match := VOLUME.fullmatch(line):
            volumes.append({"title": match[1].strip(), "keys": []})
        elif volumes and (match := HEADING.match(line)):
            key = match[1].upper()
            if key in seen:
                raise ValueError(f"卷目出现重复手稿编号：{key}")
            seen.add(key)
            volumes[-1]["keys"].append(key)
    themes = []
    for line in echo.splitlines():
        if line.startswith("## "):
            themes.append({"title": line[3:].strip(), "entries": []})
        elif themes and (match := ECHO.fullmatch(line)):
            themes[-1]["entries"].append({"key": match[1].upper(), "title": match[2]})
        elif themes and line.lstrip().startswith("- [["):
            raise ValueError(f"无法识别回声链接：{line.strip()}")
    if not volumes or not all(v["keys"] for v in volumes) or not themes or not all(t["entries"] for t in themes):
        raise ValueError("卷目或回声索引缺少可识别条目；未更新现有导航")
    return {"volumes": volumes, "themes": themes}


def load_navigation(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"volumes": [], "themes": []}
    if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in ("volumes", "themes")):
        raise ValueError("《河》导航文件格式不正确")
    def valid_group(group, field):
        return (isinstance(group, dict) and isinstance(group.get("title"), str)
                and isinstance(group.get(field), list))
    if not all(valid_group(v, "keys") and all(isinstance(key, str) for key in v["keys"]) for v in data["volumes"]):
        raise ValueError("《河》卷目格式不正确")
    if not all(valid_group(t, "entries") and all(
        isinstance(e, dict) and isinstance(e.get("key"), str) and isinstance(e.get("title"), str)
        for e in t["entries"]
    ) for t in data["themes"]):
        raise ValueError("《河》回声索引格式不正确")
    return data


async def read_local_navigation() -> dict:
    from config import DATA_DIR

    return await asyncio.to_thread(load_navigation, DATA_DIR / "river_navigation.json")


async def ensure_navigation_additions(db) -> None:
    await db.execute("""
        CREATE TABLE IF NOT EXISTS river_navigation_additions (
            chapter_id TEXT NOT NULL REFERENCES river_chapters(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('volume','echo')),
            target TEXT NOT NULL,
            PRIMARY KEY (chapter_id, kind, target)
        )
    """)


async def merge_navigation_additions(db, base: dict) -> dict:
    """只追加显示层链接，正式卷次/索引永远优先。"""
    volumes = {_volume_target(volume): volume for volume in base["volumes"]}
    themes = {theme["title"]: theme for theme in base["themes"]}
    in_volume = {key.upper() for volume in base["volumes"] for key in volume["keys"]}
    in_theme = {title: {entry["key"].upper() for entry in theme["entries"]} for title, theme in themes.items()}
    rows = await (await db.execute(
        "SELECT a.kind,a.target,c.source_key,c.title FROM river_navigation_additions a "
        "JOIN river_chapters c ON c.id=a.chapter_id WHERE c.source_key <> '' "
        "ORDER BY c.sort_order,c.created_at,c.id"
    )).fetchall()
    for kind, target, source_key, title in rows:
        key = source_key.upper()
        if kind == "volume" and target in volumes and key not in in_volume:
            volumes[target]["keys"].append(key)
            in_volume.add(key)
        elif kind == "echo" and target in themes and key not in in_theme[target]:
            themes[target]["entries"].append({"key": key, "title": title})
            in_theme[target].add(key)
    return base


def _volume_target(volume: dict) -> str:
    # 卷副标题或卷首篇变动时，已归入该卷的续篇不受影响。
    return volume["title"].split("｜", 1)[0].strip()


async def digest_navigation_choices(db, base: dict) -> dict:
    rows = await (await db.execute(
        "SELECT source_key,title FROM river_chapters WHERE status <> 'archived' AND source_key <> ''"
    )).fetchall()
    titles = {key.upper(): title for key, title in rows}
    groups = {"volume": [], "echo": []}
    for volume in base["volumes"]:
        keys = [key for key in volume["keys"] if key in titles][-4:]
        if keys:
            groups["volume"].append({"title": volume["title"], "target": _volume_target(volume),
                                     "anchors": {key: titles[key] for key in keys}})
    for theme in base["themes"]:
        anchors = {entry["key"]: titles[entry["key"]] for entry in theme["entries"] if entry["key"] in titles}
        if anchors:
            groups["echo"].append({"title": theme["title"], "target": theme["title"], "anchors": anchors})
    return groups


async def save_digest_navigation(db, chapter_id: str, raw, choices: dict) -> dict:
    """只接受本轮提供的卷/主题及其代表章；无效分类不阻挡续写。"""
    accepted = {"volume": "", "echoes": []}
    if not isinstance(raw, dict):
        return accepted

    def match(kind, value):
        if not isinstance(value, dict):
            return None
        anchor = value.get("anchor")
        if not isinstance(anchor, str):
            return None
        return next((group for group in choices.get(kind, [])
                     if value.get("title") == group["title"] and anchor in group["anchors"]), None)

    additions = []
    volume = match("volume", raw.get("volume"))
    if volume:
        additions.append((chapter_id, "volume", volume["target"]))
        accepted["volume"] = volume["title"]
    echoes = raw.get("echoes")
    if isinstance(echoes, list):
        for echo in echoes[:20]:
            theme = match("echo", echo)
            if theme and theme["title"] not in accepted["echoes"]:
                additions.append((chapter_id, "echo", theme["target"]))
                accepted["echoes"].append(theme["title"])
                if len(accepted["echoes"]) >= 3:
                    break
    if additions:
        await db.executemany("INSERT INTO river_navigation_additions(chapter_id,kind,target) VALUES(?,?,?)", additions)
    return accepted


def write_navigation(path: Path, data: dict) -> None:
    # 先完整写好再替换，避免正在读目录的请求拿到半份索引。
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book", type=Path, help="正式编排 Markdown")
    parser.add_argument("echo", type=Path, help="回声索引 Markdown")
    parser.add_argument("--output", type=Path, required=True, help="服务数据目录里的 river_navigation.json")
    args = parser.parse_args()
    data = extract_navigation(args.book.read_text(encoding="utf-8-sig"), args.echo.read_text(encoding="utf-8-sig"))
    write_navigation(args.output, data)
    print(f"已写入 {len(data['volumes'])} 卷、{len(data['themes'])} 个主题。")
