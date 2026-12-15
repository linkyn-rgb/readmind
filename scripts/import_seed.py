"""种子数据导入（设计文档 §7.7 第 3 步）。

一次性脚本，不进 app/。读 scripts/seed_data/ 下的 JSON，按依赖顺序灌库：

    categories → sources → tags → books（+三张中间表）→ chapters

三条保证：
    * 幂等：按名字 / 书名查重，已有就跳过，重跑不会重复插
    * 单事务：中途报错整体回滚，不留半截数据
    * 先自检：名字写错在动库之前就报出来，一条都不写

用法（项目根目录，用项目自己的 venv）：

    .venv\\Scripts\\python scripts\\import_seed.py --dry-run   # 只校验，不动库
    .venv\\Scripts\\python scripts\\import_seed.py             # 真灌

⚠️ 不建表：表结构已经建好，这个脚本只管灌数据。
"""
import json
import sys
from pathlib import Path

# 直接跑脚本时 cwd 是 scripts/，把项目根目录塞进 sys.path，才能 import app.*
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.database import sessionlocal
import app.models  # noqa: F401  必须 import 一次，模型才会注册到 base.metadata
from app.models import Book, Category, Chapter, Source, Tags

DATA_DIR = Path(__file__).resolve().parent / "seed_data"

# 目标规模（设计文档 §7.7），只用来打提示，不卡死
TARGET_BOOKS = 40
TARGET_BOOKS_WITH_CONTENT = 15


# ---------------------------------------------------------------- 读数据

def load(name: str) -> dict | list:
    """读一个种子文件。JSON 里不放注释键，字段说明全在 README.md。"""
    with open(DATA_DIR / name, encoding="utf-8") as f:
        return json.load(f)


def load_seed_data() -> dict:
    """五个文件一次读完，打包成一个种子对象。"""
    return {
        "categories": load("categories.json"),   # [{name, children: [...]}, ...]
        "sources": load("sources.json"),         # ["日本轻小说", ...]
        "tags": load("tags.json"),               # ["雨果奖", ...]
        "books": load("books.json"),             # [{title, categories, tags, ...}, ...]
        "chapters": load("chapters.json"),       # {书名: [{seq, title, content}, ...]}
    }


def subcategory_names(categories: list) -> list[str]:
    """把两级树摊平成一列小类名。"""
    return [child for parent in categories for child in parent["children"]]


# ---------------------------------------------------------------- 自检

def validate(seed: dict) -> list[str]:
    """动库之前自检：返回错误清单，空列表 = 通过。

    只查「名字写没写错」这一类，查不出业务错（比如书挂错分类）。
    """
    return _check_taxonomy(seed) + _check_books(seed)


def _check_taxonomy(seed: dict) -> list[str]:
    """分类树和标签池自身是否自洽：重复名、大小类撞名。"""
    errors = []
    parents = [parent["name"] for parent in seed["categories"]]
    children = subcategory_names(seed["categories"])

    if len(children) != len(set(children)):
        errors.append(f"子类名字有重复：{len(children)} 条，去重后 {len(set(children))} 条")
    if len(seed["tags"]) != len(set(seed["tags"])):
        errors.append("标签池有重复名字")
    if set(parents) & set(children):
        errors.append(f"大类名和小类名撞了：{set(parents) & set(children)}")
    return errors


def _check_books(seed: dict) -> list[str]:
    """每本书引用的分类 / 来源 / 标签是否都在池子里，标签数对不对。"""
    errors = []
    sub_names = set(subcategory_names(seed["categories"]))
    source_names = set(seed["sources"])
    tag_names = set(seed["tags"])

    for book in seed["books"]:
        title = book.get("title") or "<无书名>"
        categories = book.get("categories", [])
        sources = book.get("sources", [])
        tags = book.get("tags", [])

        if not book.get("title"):
            errors.append("有一本书没有 title")
        errors += [f"《{title}》的分类「{c}」不在 36 个小类里" for c in categories if c not in sub_names]
        errors += [f"《{title}》的来源「{s}」不在 5 个来源里" for s in sources if s not in source_names]
        errors += [f"《{title}》的标签「{t}」不在标签池里" for t in tags if t not in tag_names]
        if not 3 <= len(tags) <= 5:
            errors.append(f"《{title}》的标签数是 {len(tags)}，要求 3–5 个")
        if not categories:
            errors.append(f"《{title}》一个分类都没挂")

    titles = {book.get("title") for book in seed["books"]}
    errors += [f"chapters.json 里的《{t}》在书单里不存在" for t in seed["chapters"] if t not in titles]
    return errors


def hints(seed: dict) -> list[str]:
    """规模是否到位——只提示，不拦。"""
    books_with_content = len(seed["chapters"])
    lines = []
    if len(seed["books"]) != TARGET_BOOKS:
        lines.append(f"books.json 现有 {len(seed['books'])} 本，目标是 {TARGET_BOOKS} 本")
    if books_with_content != TARGET_BOOKS_WITH_CONTENT:
        lines.append(f"chapters.json 现有 {books_with_content} 本带正文，目标约 {TARGET_BOOKS_WITH_CONTENT} 本")
    return lines


# ---------------------------------------------------------------- 灌库

def import_all(seed: dict) -> dict:
    """按依赖顺序灌完所有表，一个事务，返新建条数。"""
    db = sessionlocal()
    try:
        counts = {}
        # 大类别、小类要父类 id，所以顺序不能换
        counts["categories"] = _import_categories(db, seed["categories"])
        counts["sources"] = _import_by_name(db, Source, seed["sources"])
        counts["tags"] = _import_by_name(db, Tags, seed["tags"])
        counts["books"] = _import_books(db, seed)
        counts["chapters"] = _import_chapters(db, seed)
        db.commit()          # 全对才落库
        return counts
    except Exception:
        db.rollback()        # 任何一步出错，这个事务里插的全撤掉
        raise
    finally:
        db.close()


def _import_by_name(db, model, names: list[str]) -> int:
    """按名字批量 get_or_create；返回新建条数。来源、标签都走这里。

    先一次查出已存在的名字，再只插缺的——不逐条查库。
    """
    existing = {name for (name,) in db.query(model.name).filter(model.name.in_(names))} if names else set()
    for name in names:
        if name not in existing:
            db.add(model(name=name))
    db.flush()
    return len(set(names) - existing)


def _import_categories(db, categories: list) -> int:
    """先灌 5 个大类，拿回 id 再灌 36 个小类。"""
    created = _import_by_name(db, Category, [parent["name"] for parent in categories])
    parent_ids = {
        category.name: category.id
        for category in db.query(Category).filter(Category.parent_id.is_(None)).all()
    }
    existing_children = {
        name for (name,) in db.query(Category.name).filter(Category.parent_id.isnot(None))
    }

    for parent in categories:
        for child in parent["children"]:
            if child in existing_children:
                continue
            db.add(Category(name=child, parent_id=parent_ids[parent["name"]]))
            created += 1
    db.flush()
    return created


def _import_books(db, seed: dict) -> int:
    """插书，三道关系（分类 / 来源 / 标签）用对象列表赋值，中间表由 SQLAlchemy 代写。"""
    categories = {c.name: c for c in db.query(Category).filter(Category.parent_id.isnot(None))}
    sources = {s.name: s for s in db.query(Source)}
    tags = {t.name: t for t in db.query(Tags)}
    existing_titles = {title for (title,) in db.query(Book.title)}

    created = 0
    for spec in seed["books"]:
        if spec["title"] in existing_titles:
            print(f"  跳过已存在的书：《{spec['title']}》")
            continue
        db.add(Book(
            title=spec["title"],
            author=spec.get("author", ""),
            isbn=spec.get("isbn"),
            desc=spec.get("desc"),
            cover=spec.get("cover"),
            author_bio=spec.get("author_bio"),
            categories=[categories[name] for name in spec.get("categories", [])],
            sources=[sources[name] for name in spec.get("sources", [])],
            tags=[tags[name] for name in spec.get("tags", [])],
        ))
        db.flush()           # 立刻拿 book.id，给章节用
        created += 1
    return created


def _import_chapters(db, seed: dict) -> int:
    """按书名找 book_id 插章节；(book_id, seq) 已存在的跳过。"""
    created = 0
    for title, rows in seed["chapters"].items():
        book = db.query(Book).filter_by(title=title).one_or_none()
        if book is None:
            raise RuntimeError(f"章节引用的《{title}》不在书单里")
        existing_seqs = {seq for (seq,) in db.query(Chapter.seq).filter_by(book_id=book.id)}
        for row in rows:
            if row["seq"] in existing_seqs:
                continue
            db.add(Chapter(book_id=book.id, seq=row["seq"],
                           title=row["title"], content=row.get("content", "")))
            created += 1
    return created


# ---------------------------------------------------------------- 收尾

def summary_lines() -> list[str]:
    """灌完对一次总数，和设计文档 §7.7 的核对口径对齐。"""
    db = sessionlocal()
    try:
        total_categories = db.query(Category).count()
        total_books = db.query(Book).count()
        total_chapters = db.query(Chapter).count()
        total_tags = db.query(Tags).count()
        # 半本 = chapters 里 0 行的书，所以「有正文」= chapter 表里出现过的 book_id 去重数
        books_with_content = db.query(Chapter.book_id).distinct().count()
    finally:
        db.close()

    return [
        f"库内：分类 {total_categories} 个（应 41）、书 {total_books} 本（应 40）、"
        f"章节 {total_chapters} 条、标签 {total_tags} 个",
        f"带正文 {books_with_content} 本（目标约 15），半本 {total_books - books_with_content} 本（目标 25）",
    ]


def main() -> None:
    seed = load_seed_data()

    errors = validate(seed)
    if errors:
        print("自检没通过，一条都没写：")
        for error in errors:
            print("  ×", error)   # 用 GBK 里有的符号，重定向输出时不会崩
        raise SystemExit(1)
    print("自检通过。")

    for line in hints(seed):
        print(f"[提示] {line}")

    if "--dry-run" in sys.argv:
        print(f"[dry-run] 分类 {len(seed['categories'])} 大类 + {len(subcategory_names(seed['categories']))} 小类、"
              f"来源 {len(seed['sources'])}、标签 {len(seed['tags'])}、"
              f"书 {len(seed['books'])}、带正文 {len(seed['chapters'])}")
        return

    counts = import_all(seed)
    print("导入完成：", "，".join(f"{table} +{n}" for table, n in counts.items()))
    for line in summary_lines():
        print(line)


if __name__ == "__main__":
    main()
