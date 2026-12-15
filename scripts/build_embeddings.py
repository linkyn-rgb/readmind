"""生成图书语义向量。"""
import hashlib
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core import ai as ai_core
from app.core.config import settings
from app.database import sessionlocal
import app.models  # noqa: F401
from app.models import Book, BookEmbedding, Category


def build_text(book: Book, category_map: dict[int, Category]) -> str:
    """拼出参与向量化的文本。"""
    category_names: set[str] = set()
    for category in book.categories:
        category_names.add(category.name)
        parent = category_map.get(category.parent_id) if category.parent_id else None
        if parent is not None:
            category_names.add(parent.name)
    tag_names = sorted({tag.name for tag in book.tags if tag.name})
    chapter_titles = [
        chapter.title
        for chapter in sorted(book.chapters, key=lambda item: item.seq)
        if chapter.title
    ]
    return "\n".join(
        [
            f"书名：{book.title}",
            f"作者：{book.author}",
            f"分类：{'、'.join(sorted(category_names))}",
            f"标签：{'、'.join(tag_names)}",
            f"章节：{'、'.join(chapter_titles)}",
        ]
    )


def main() -> int:
    db = sessionlocal()
    try:
        category_map = {category.id: category for category in db.scalars(select(Category)).all()}
        books = db.scalars(
            select(Book).options(
                selectinload(Book.categories),
                selectinload(Book.tags),
                selectinload(Book.chapters),
            )
        ).all()
        existing = {row.book_id: row for row in db.scalars(select(BookEmbedding)).all()}

        pending: list[tuple[Book, str, str]] = []
        skipped = 0
        for book in books:
            text = build_text(book, category_map)
            source_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
            row = existing.get(book.id)
            if row is not None and row.source_hash == source_hash and row.model == settings.AI_EMBEDDING_MODEL:
                skipped += 1
                continue
            pending.append((book, text, source_hash))

        print(f"书 {len(books)} 本：跳过 {skipped} 本，待生成/刷新 {len(pending)} 本")
        if "--dry-run" in sys.argv:
            for book, _, _ in pending:
                print(f"  待处理：{book.id} {book.title}")
            return 0
        if pending and not ai_core.is_configured():
            print("DASHSCOPE_API_KEY 未配置，无法生成向量。")
            return 1

        batch_size = max(1, int(settings.AI_EMBEDDING_BATCH_SIZE))
        done = 0
        for start in range(0, len(pending), batch_size):
            batch = pending[start : start + batch_size]
            vectors = ai_core.embed_texts([text for _, text, _ in batch])
            if len(vectors) != len(batch):
                raise RuntimeError("embedding 返回数量与请求不一致")
            for (book, _, source_hash), vector in zip(batch, vectors):
                row = existing.get(book.id)
                if row is None:
                    row = BookEmbedding(book_id=book.id)
                    db.add(row)
                row.vector = vector
                row.dim = len(vector)
                row.model = settings.AI_EMBEDDING_MODEL
                row.source_hash = source_hash
                row.updated_at = datetime.now()
            db.commit()
            done += len(batch)
            print(f"  已生成 {done}/{len(pending)}")

        print(f"完成：写入/刷新 {done} 本，跳过 {skipped} 本。")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
