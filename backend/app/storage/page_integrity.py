"""Integrity of the disposable primary text layer, independent of the PDF file."""
from hashlib import sha256
from math import isfinite

from app.schemas.bookpack import PAGE_EXTRACTION_VERSION, PagesDocument


class OutdatedPages(ValueError):
    pass


_NEW_BLOCK_FIELDS = {"level", "inline_styles", "table_rows"}


def payload_digest(doc: PagesDocument) -> str:
    data = doc.model_dump_json(exclude={"payload_sha256"})
    return sha256(data.encode()).hexdigest()


def _legacy_payload_digest(doc: PagesDocument) -> str:
    data = doc.model_dump_json(
        exclude={
            "payload_sha256": True,
            "pages": {"__all__": {"blocks": {"__all__": _NEW_BLOCK_FIELDS}}},
        }
    )
    return sha256(data.encode()).hexdigest()


def validate_pages(
    doc: PagesDocument,
    source_sha256: str,
    page_count: int,
    *,
    has_text: bool = True,
    expected_slot: str = "primary",
) -> None:
    if doc.doc_slot != expected_slot or not doc.pages or len(doc.pages) != doc.page_count:
        raise ValueError("逐页文本缺页或文档槽位错误")
    if doc.page_count != page_count or (
        doc.source_sha256 is not None and doc.source_sha256 != source_sha256
    ):
        raise OutdatedPages("逐页文本与书包中的原始 PDF 记录不一致")
    if doc.extractor_version is not None and doc.extractor_version != PAGE_EXTRACTION_VERSION:
        raise OutdatedPages("文本提取版本不匹配")
    for n, page in enumerate(doc.pages, 1):
        if page.page_num != n or not all(isfinite(v) and v > 0 for v in (page.width_pt, page.height_pt)):
            raise ValueError(f"第 {n} 页页序或尺寸异常")
        for block in page.blocks:
            if len(block.bbox) != 4 or not all(0 <= v <= 1 for v in block.bbox):
                raise ValueError(f"第 {n} 页坐标损坏")
            x, y, right, bottom = block.bbox
            if x >= right or y >= bottom:
                raise ValueError(f"第 {n} 页坐标范围错误")
        body = " ".join(b.text for b in page.blocks if b.kind != "header_footer")
        if body.split() != page.text.split():
            raise ValueError(f"第 {n} 页正文和文本块不一致")
    # A scan is valid only if explicitly declared, sealed and bound to this PDF.
    if not any(page.text.strip() for page in doc.pages):
        if has_text or doc.extractor_version is None:
            raise ValueError("全书缺少正文")
    elif not has_text:
        raise ValueError("扫描件的逐页索引与清单不符")
    if doc.extractor_version is not None:
        if not doc.source_sha256:
            raise ValueError("逐页文本或坐标校验失败")
        if doc.payload_sha256 != payload_digest(doc):
            all_new_none = all(
                blk.level is None and blk.inline_styles is None and blk.table_rows is None
                for pg in doc.pages
                for blk in pg.blocks
            )
            if not (all_new_none and doc.payload_sha256 == _legacy_payload_digest(doc)):
                raise ValueError("逐页文本或坐标校验失败")
