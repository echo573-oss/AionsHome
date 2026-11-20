"""从本地《河》手稿提取卷目与回声索引，不复制正文。"""
import argparse
import json
import os
import re
import tempfile
from pathlib import Path


CHAPTER_KEY = r"(?:RAW-\d+|\d+)-RIVER-\d+"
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
    return data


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
