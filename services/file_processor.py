"""File inspection, page range parsing, PDF rendering, and Pillow image editing."""

from __future__ import annotations

import io
import os
import re
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageEnhance, ImageOps

from config import ALLOWED_IMAGE_EXTENSIONS, ALLOWED_PDF_EXTENSIONS, ALLOWED_WORD_EXTENSIONS

try:
    import fitz  # PyMuPDF
except ImportError:  # pragma: no cover
    fitz = None

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover
    PdfReader = None


_UNSAFE_FS_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_display_filename(filename: str) -> str:
    """Keep readable Unicode filename while stripping path traversal and control chars."""
    base = Path(filename or "upload").name
    cleaned = "".join(ch for ch in base if ch >= " " and ch not in '<>:"/\\|?*')
    return cleaned.strip() or "upload"


def build_stored_filename(original_filename: str) -> tuple[str, str]:
    """Return (extension_lowercase, safe_disk_filename)."""
    base = Path(original_filename or "file").name
    ext = Path(base).suffix.lstrip(".").lower()
    stem = Path(base).stem
    safe_stem = _UNSAFE_FS_CHARS.sub("_", stem).strip("._")[:60] or "document"
    unique = uuid.uuid4().hex[:12]
    return ext, f"{unique}_{safe_stem}.{ext}"


def is_allowed_extension(ext: str) -> bool:
    ext_l = (ext or "").lower().lstrip(".")
    return (
        ext_l in ALLOWED_IMAGE_EXTENSIONS
        or ext_l in ALLOWED_PDF_EXTENSIONS
        or ext_l in ALLOWED_WORD_EXTENSIONS
    )


def convert_word_to_pdf(file_path: str | Path, output_path: str | Path) -> None:
    """Convert a Word document to PDF using Microsoft Word installed on Windows."""
    try:
        import pythoncom
        import win32com.client
    except ImportError as exc:
        raise RuntimeError(
            "Microsoft Word is required to print DOC/DOCX files. Install Word on the print server."
        ) from exc

    pythoncom.CoInitialize()
    word = None
    document = None
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        word.AutomationSecurity = 3
        document = word.Documents.Open(
            str(file_path),
            ConfirmConversions=False,
            ReadOnly=True,
            AddToRecentFiles=False,
            NoEncodingDialog=True,
            Visible=False,
        )
        document.ExportAsFixedFormat(str(output_path), 17)
    except Exception as exc:
        remove_file_safely(str(output_path))
        raise ValueError(f"Could not convert Word document to PDF: {exc}") from exc
    finally:
        try:
            if document is not None:
                document.Close(False)
        finally:
            try:
                if word is not None:
                    word.Quit()
            finally:
                pythoncom.CoUninitialize()


def inspect_uploaded_file(file_path: str | Path, ext: str) -> dict[str, Any]:
    """Validate uploaded PDF or image and detect exact page count."""
    ext_l = ext.lower().lstrip(".")
    path_str = str(file_path)

    if ext_l in ALLOWED_IMAGE_EXTENSIONS:
        try:
            with Image.open(path_str) as img:
                img.verify()
        except Exception as exc:
            raise ValueError(f"Invalid or corrupted image file: {exc}") from exc
        return {"file_type": "image", "total_pages": 1}

    if ext_l in ALLOWED_PDF_EXTENSIONS:
        if fitz is not None:
            try:
                with fitz.open(path_str) as doc:
                    if doc.needs_pass:
                        raise ValueError(
                            "This PDF is password-protected. Please remove the password before uploading."
                        )
                    pages = doc.page_count
                    if pages < 1:
                        raise ValueError("PDF has no printable pages.")
                    return {"file_type": "pdf", "total_pages": int(pages)}
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(f"Could not read PDF file: {exc}") from exc

        if PdfReader is not None:
            try:
                reader = PdfReader(path_str)
                if reader.is_encrypted:
                    raise ValueError(
                        "This PDF is password-protected. Please remove the password before uploading."
                    )
                pages = len(reader.pages)
                if pages < 1:
                    raise ValueError("PDF has no printable pages.")
                return {"file_type": "pdf", "total_pages": int(pages)}
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(f"Could not read PDF file: {exc}") from exc

        raise RuntimeError("Neither PyMuPDF (fitz) nor pypdf is installed.")

    raise ValueError(
        f"Unsupported file type '.{ext_l}'. Please upload DOC, DOCX, PDF, JPG, PNG, or WEBP."
    )


def combine_files_as_pdf(file_paths: list[str | Path], output_path: str | Path) -> int:
    """Combine supported documents and images into one PDF, returning its page count."""
    if fitz is None:
        raise RuntimeError("PyMuPDF (fitz) is required to combine multiple files.")

    combined = fitz.open()
    try:
        for file_path in file_paths:
            path = Path(file_path)
            ext = path.suffix.lstrip(".").lower()
            if ext == "pdf":
                with fitz.open(str(path)) as source:
                    combined.insert_pdf(source)
                continue

            image = load_oriented_rgb_image(path)
            image_bytes = io.BytesIO()
            image.save(image_bytes, format="PNG")
            with fitz.open(stream=image_bytes.getvalue(), filetype="png") as source:
                pdf_bytes = source.convert_to_pdf()
            with fitz.open(stream=pdf_bytes, filetype="pdf") as source_pdf:
                combined.insert_pdf(source_pdf)

        if combined.page_count < 1:
            raise ValueError("The selected files contain no printable pages.")
        combined.save(str(output_path), garbage=4, deflate=True)
        return combined.page_count
    finally:
        combined.close()


def format_page_list_compact(pages: list[int]) -> str:
    """Compress sorted 1-based page list like [1,2,3,5,7,8] into '1-3, 5, 7-8'."""
    if not pages:
        return ""
    sorted_p = sorted(set(pages))
    ranges: list[str] = []
    start = prev = sorted_p[0]
    for p in sorted_p[1:]:
        if p == prev + 1:
            prev = p
        else:
            ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
            start = prev = p
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
    return ", ".join(ranges)


def parse_page_range(range_str: str | None, total_pages: int) -> tuple[list[int], str]:
    """
    Parse page range string such as '1-5' or '1,3,5' against total_pages.
    Empty or 'ALL' returns all pages [1..total_pages].
    Returns (sorted_unique_pages, display_range_str).
    """
    raw = (range_str or "").strip()
    if not raw or raw.upper() == "ALL":
        all_pages = list(range(1, total_pages + 1))
        return all_pages, "ALL"

    selected: set[int] = set()
    parts = [p.strip() for p in raw.split(",")]
    for part in parts:
        if not part:
            raise ValueError("Page range contains an empty entry near a comma.")
        if "-" in part:
            bounds = part.split("-")
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise ValueError(f"Invalid range '{part}'. Use formats like '1-5' or '1,3,5'.")
            start = int(bounds[0].strip())
            end = int(bounds[1].strip())
            if start < 1 or end > total_pages:
                raise ValueError(
                    f"Page range '{part}' is out of bounds (file has {total_pages} page{'s' if total_pages != 1 else ''})."
                )
            if start > end:
                raise ValueError(f"Invalid range '{part}': start page ({start}) cannot exceed end page ({end}).")
            selected.update(range(start, end + 1))
        else:
            if not part.isdigit():
                raise ValueError(f"Invalid page number '{part}'. Use numbers and dashes like '1-5, 8'.")
            num = int(part)
            if num < 1 or num > total_pages:
                raise ValueError(
                    f"Page {num} is out of bounds (file has {total_pages} page{'s' if total_pages != 1 else ''})."
                )
            selected.add(num)

    if not selected:
        raise ValueError("Please select at least one valid page or click Skip.")

    ordered = sorted(selected)
    if len(ordered) == total_pages and ordered == list(range(1, total_pages + 1)):
        return ordered, "ALL"
    return ordered, format_page_list_compact(ordered)


def render_pdf_page_png(file_path: str | Path, page_num: int, dpi: int = 120) -> bytes:
    """Render a single 1-based PDF page to PNG bytes for browser preview."""
    if fitz is None:
        raise RuntimeError("PyMuPDF (fitz) is required for PDF page preview rendering.")
    with fitz.open(str(file_path)) as doc:
        if page_num < 1 or page_num > doc.page_count:
            raise ValueError(f"Page {page_num} out of range (1..{doc.page_count}).")
        page = doc[page_num - 1]
        zoom = dpi / 72.0
        matrix = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        return pix.tobytes("png")


def render_pdf_page_pil(file_path: str | Path, page_num: int, dpi: int = 300) -> Image.Image:
    """Render a single 1-based PDF page to a PIL RGB Image for printing."""
    if fitz is None:
        raise RuntimeError("PyMuPDF (fitz) is required for printing PDFs.")
    with fitz.open(str(file_path)) as doc:
        if page_num < 1 or page_num > doc.page_count:
            raise ValueError(f"Page {page_num} out of range (1..{doc.page_count}).")
        page = doc[page_num - 1]
        zoom = dpi / 72.0
        matrix = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        return img


def load_oriented_rgb_image(file_path: str | Path) -> Image.Image:
    """Load an image, apply EXIF orientation, and flatten alpha onto white paper."""
    with Image.open(str(file_path)) as src:
        transposed = ImageOps.exif_transpose(src)
        if transposed.mode in ("RGBA", "LA") or (
            transposed.mode == "P" and "transparency" in transposed.info
        ):
            rgba = transposed.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            return bg
        return transposed.convert("RGB")


def render_image_preview_png(file_path: str | Path, max_dim: int = 1600) -> bytes:
    """Return an EXIF-oriented PNG preview for an uploaded/edited image."""
    img = load_oriented_rgb_image(file_path)
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def apply_image_edits(
    original_path: str | Path,
    output_path: str | Path,
    *,
    rotate_deg: int = 0,
    crop_norm: dict[str, float] | None = None,
    brightness: float = 1.0,
    contrast: float = 1.0,
) -> dict[str, Any]:
    """
    Apply rotation, normalized crop ({x, y, w, h} in 0..1 on rotated image),
    brightness, and contrast to an image and save to output_path.
    """
    img = load_oriented_rgb_image(original_path)

    rot = int(rotate_deg) % 360
    if rot != 0:
        # PIL rotates counter-clockwise; negative angle rotates clockwise
        img = img.rotate(-rot, expand=True)

    if crop_norm:
        x = max(0.0, min(1.0, float(crop_norm.get("x", 0.0))))
        y = max(0.0, min(1.0, float(crop_norm.get("y", 0.0))))
        w = max(0.01, min(1.0 - x, float(crop_norm.get("w", 1.0))))
        h = max(0.01, min(1.0 - y, float(crop_norm.get("h", 1.0))))
        if not (x == 0.0 and y == 0.0 and w >= 0.999 and h >= 0.999):
            iw, ih = img.size
            left = int(round(x * iw))
            top = int(round(y * ih))
            right = max(left + 1, min(iw, int(round((x + w) * iw))))
            bottom = max(top + 1, min(ih, int(round((y + h) * ih))))
            img = img.crop((left, top, right, bottom))

    b_val = max(0.2, min(2.5, float(brightness)))
    c_val = max(0.2, min(2.5, float(contrast)))
    if abs(b_val - 1.0) > 1e-3:
        img = ImageEnhance.Brightness(img).enhance(b_val)
    if abs(c_val - 1.0) > 1e-3:
        img = ImageEnhance.Contrast(img).enhance(c_val)

    img.save(str(output_path), format="PNG")
    return {"width": img.width, "height": img.height}


def remove_file_safely(path_str: str | None) -> bool:
    """Delete a file on disk if it exists, ignoring missing file errors."""
    if not path_str:
        return False
    try:
        p = Path(path_str)
        if p.is_file():
            os.remove(p)
            return True
    except OSError:
        return False
    return False
