"""从 GitHub 公版文本库抓正文，生成 seed_data/chapters.json。

来源（都是公版，仓库里按章 / 按篇拆好的纯文本）：
    xp44mm/hanchuancaolu  古典长篇，每回一个 txt，文件名带序号和回目
    Ac-heron/luxun        鲁迅全集，每篇一个 md

只抓每本前 CHAPTERS_PER_BOOK 章——demo 演示翻页 / 进度 / 阅读时长够用，
全书灌进来是 10MB 级文本，没有收益。

用法（项目根目录）：
    .venv\\Scripts\\python scripts\\fetch_chapters.py

抓完的原文缓存在 scripts/.cache/，重跑不会重复下载。要重新抓就删掉 .cache。
"""
import json
import re
import subprocess
import sys
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "seed_data"
CACHE = Path(__file__).resolve().parent / ".cache"

CHAPTERS_PER_BOOK = 8

GITHUB = "https://api.github.com/repos/{repo}/git/trees/master?recursive=1"
RAW = "https://raw.githubusercontent.com/{repo}/master/{path}"

# books.json 里的书名 → 仓库里的目录名（繁简不统一，按仓库实际的来）
CLASSIC_DIRS = {
    "红楼梦": "紅樓夢",
    "三国演义": "三國演義",
    "西游记": "西遊記",
    "水浒传": "水滸傳",
    "儒林外史": "儒林外史",
    "聊斋志异": "聊齋志異",
    "封神演义": "封神演义",
    "喻世明言": "喻世明言",
    "警世通言": "警世通言",
    "初刻拍案惊奇": "初刻拍案惊奇",
}

# 个别书在仓库里是 html（<h2> 篇名 + 若干 <p>），和 txt 分开处理
CLASSIC_HTML = {"聊斋志异"}
# 有些目录开头带序言（000 自序），不算正文章节
SKIP_PREFIX = {"聊斋志异": "000"}

# 鲁迅：按书的原顺序手排前 8 篇，不靠文件名排序（文件名是拼音/笔画序，不是章序）
LUXUN_FILES = {
    "呐喊": ["《呐喊》自序", "狂人日记", "孔乙己", "药", "明天", "一件小事", "头发的故事", "风波"],
    "彷徨": ["祝福", "在酒楼上", "幸福的家庭", "肥皂", "长明灯", "示众", "高老夫子", "孤独者"],
    "野草": ["《野草》题辞", "秋夜", "影的告别", "求乞者", "我的失恋", "复仇", "复仇〔其二〕", "希望"],
    "朝花夕拾": ["《朝花夕拾》小引", "狗·猫·鼠", "阿长与山海经", "二十四孝图", "五猖会",
                 "无常", "从百草园到三味书屋", "父亲的病"],
    "故事新编": ["序言", "补天", "奔月", "理水", "采薇", "铸剑", "出关", "非攻"],
}


def curl(url: str) -> bytes:
    """调系统 curl。Windows 上 Python 自带 SSL 会卡证书吊销检查，curl 加 --ssl-no-revoke 稳。"""
    out = subprocess.run(
        ["curl", "-sS", "--ssl-no-revoke", "-m", "60", "-A", "readmind-seed/1.0", url],
        capture_output=True, check=True,
    )
    return out.stdout


def fetch_cached(url: str, cache_name: str) -> bytes:
    """先看 .cache 里有没有，没有再下。"""
    CACHE.mkdir(exist_ok=True)
    path = CACHE / cache_name
    if path.exists():
        return path.read_bytes()
    data = curl(url)
    path.write_bytes(data)
    return data


def repo_tree(repo: str, cache_name: str) -> list[str]:
    """拿仓库全部文件路径。缓存在本地，反复跑不再打 API。"""
    raw = fetch_cached(GITHUB.format(repo=repo), cache_name)
    tree = json.loads(raw.decode("utf-8"))["tree"]
    return [item["path"] for item in tree if item["type"] == "blob"]


# ---------------------------------------------------------------- 清洗

def clean_classic(raw: bytes) -> tuple[str, str]:
    """古典 txt：首行是回目，后面是正文。返回 (标题, 正文)。"""
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    lines = [line.strip() for line in text.split("\n")]
    lines = [line for line in lines if line]
    if not lines:
        return "", ""
    title = lines[0]
    body = "\n\n".join(lines[1:])
    return title, body


def clean_html(raw: bytes) -> tuple[str, str]:
    """聊斋这类 html：<h2> 是篇名，每个 <p> 一段。"""
    import html as html_lib
    text = raw.decode("utf-8-sig")
    title_match = re.search(r"<h2[^>]*>(.*?)</h2>", text, re.S)
    title = html_lib.unescape(re.sub(r"<[^>]+>", "", title_match.group(1))).strip() if title_match else ""
    paragraphs = []
    for chunk in re.findall(r"<p[^>]*>(.*?)</p>", text, re.S):
        plain = html_lib.unescape(re.sub(r"<[^>]+>", "", chunk)).strip()
        if plain:
            paragraphs.append(plain)
    return title, "\n\n".join(paragraphs)


def clean_luxun(raw: bytes, fallback_title: str) -> tuple[str, str]:
    """鲁迅 md：去掉 ``` 代码围栏和末尾注释块，把被硬折行的段落重新拼回去。"""
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    text = "\n".join(line for line in text.split("\n") if not line.startswith("```"))

    # 注释块：从「□注释」或「注释」那一行开始全部砍掉（文末的尾注）
    cut = re.search(r"^[□\s]*注释\s*$", text, re.M)
    if cut:
        text = text[: cut.start()]

    blocks = []
    for block in re.split(r"\n\s*\n", text):
        # 段内被硬折行：每一行去掉行首全角 / 半角空格后直接拼起来
        joined = "".join(line.strip() for line in block.split("\n") if line.strip())
        if joined:
            blocks.append(joined)

    # 有的文件开头粘了目录：一行「《野草》目录：」加一大串没有标点的篇名。
    # 目录块的特征是一整块里一个句读都没有，正文段落不可能这样。
    def is_toc(block: str) -> bool:
        return "目录" in block or (len(block) < 400 and not re.search(r"[，。！？；：、“”‘’》]", block))

    blocks = [b for b in blocks if not is_toc(b)]
    if not blocks:
        return fallback_title, ""

    # 篇名用文件名：正文里的第一块常常带 ⑴ 注号或被硬折行，不如文件名干净
    title = re.sub(r"[⑴-⒇]", "", fallback_title).strip()
    # 首块如果就是篇名本身（如「狂人日记」），从正文里去掉
    if blocks[0].replace(" ", "") == title.replace(" ", ""):
        blocks = blocks[1:]
    return title, "\n\n".join(blocks)


# ---------------------------------------------------------------- 主流程

def build() -> dict:
    chapters: dict[str, list[dict]] = {}

    # 古典：文件名带 001/002 序号，排序即章序
    han_tree = repo_tree("xp44mm/hanchuancaolu", "tree_han.json")
    for title, dirname in CLASSIC_DIRS.items():
        prefix = f"{dirname}/"
        ext = ".html" if title in CLASSIC_HTML else ".txt"
        skip = SKIP_PREFIX.get(title, "")
        files = sorted(path for path in han_tree if path.startswith(prefix) and path.endswith(ext))
        if skip:
            files = [path for path in files if not Path(path).name.startswith(skip)]
        files = files[:CHAPTERS_PER_BOOK]
        rows = []
        for seq, path in enumerate(files, start=1):
            name = f"classic_{dirname}_{seq}{ext}"
            raw = fetch_cached(RAW.format(repo="xp44mm/hanchuancaolu", path=quote(path)), name)
            chapter_title, content = clean_html(raw) if ext == ".html" else clean_classic(raw)
            rows.append({"seq": seq, "title": chapter_title, "content": content})
        chapters[title] = rows
        print(f"  {title}: {len(rows)} 章")

    # 鲁迅：按手排的篇目取文件
    luxun_tree = repo_tree("Ac-heron/luxun", "tree_luxun.json")
    by_stem = {Path(path).stem: path for path in luxun_tree if path.startswith("全集/")}
    for title, names in LUXUN_FILES.items():
        rows = []
        for seq, name in enumerate(names, start=1):
            path = by_stem.get(name)
            if path is None:
                print(f"  [跳过] 《{title}》找不到篇目：{name}")
                continue
            raw = fetch_cached(RAW.format(repo="Ac-heron/luxun", path=quote(path)), f"luxun_{name}.md")
            chapter_title, content = clean_luxun(raw, name)
            rows.append({"seq": len(rows) + 1, "title": chapter_title, "content": content})
        chapters[title] = rows
        print(f"  {title}: {len(rows)} 篇")

    return chapters


def quote(path: str) -> str:
    """路径里有中文和空格，要百分号编码才能进 URL。"""
    from urllib.parse import quote as q
    return q(path, safe="/")


def main() -> None:
    print("开始抓正文（每本前 %d 章）…" % CHAPTERS_PER_BOOK)
    chapters = build()

    out = DATA_DIR / "chapters.json"
    out.write_text(json.dumps(chapters, ensure_ascii=False, indent=1), encoding="utf-8")

    total_chars = sum(len(row["content"]) for rows in chapters.values() for row in rows)
    print(f"\n写入 {out.name}：{len(chapters)} 本、{sum(len(v) for v in chapters.values())} 章、"
          f"{total_chars} 字")
    if len(chapters) != 15:
        print(f"[提示] 抓到 {len(chapters)} 本，books.json 里带正文的目标是 15 本")


if __name__ == "__main__":
    sys.exit(main())
