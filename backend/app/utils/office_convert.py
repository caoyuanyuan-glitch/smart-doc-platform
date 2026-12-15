"""LibreOffice-backed conversion between legacy Office and OOXML formats.

Legacy binary formats (.doc/.ppt/.xls) cannot be read by python-docx,
python-pptx or openpyxl, so translation routes through their OOXML twins and
the delivered file is converted back to the uploaded format.
"""

import os
import shutil
import subprocess
import tempfile


LEGACY_OFFICE_TO_OOXML = {
    ".doc": "docx",
    ".ppt": "pptx",
    ".xls": "xlsx",
}
OOXML_TO_LEGACY_OFFICE = {ooxml: legacy for legacy, ooxml in LEGACY_OFFICE_TO_OOXML.items()}


def find_soffice() -> str:
    """Return the LibreOffice executable used for conversion."""
    configured = os.environ.get("SOFFICE_BIN", "").strip()
    if configured:
        return configured
    return shutil.which("soffice") or shutil.which("libreoffice") or ""


def convert_with_soffice(source_path: str, target_ext: str, target_dir: str) -> str:
    """Convert an Office file with LibreOffice headless, returning the new path.

    A per-call user profile keeps concurrent jobs from contending over the
    singleton LibreOffice instance, which otherwise fails with a lock error.
    """
    soffice = find_soffice()
    if not soffice:
        raise RuntimeError(
            "服务器缺少 LibreOffice，无法处理 .doc/.ppt/.xls。请联系管理员安装 libreoffice。"
        )
    os.makedirs(target_dir, exist_ok=True)
    target_ext = target_ext.lstrip(".").lower()
    expected = os.path.join(
        target_dir, f"{os.path.splitext(os.path.basename(source_path))[0]}.{target_ext}"
    )
    with tempfile.TemporaryDirectory(prefix="lo_profile_") as profile:
        command = [
            soffice,
            "--headless",
            "--norestore",
            "--nolockcheck",
            "--nodefault",
            f"-env:UserInstallation=file://{profile}",
            "--convert-to",
            target_ext,
            "--outdir",
            target_dir,
            source_path,
        ]
        try:
            result = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=180,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("LibreOffice 转换超时，请重试或简化文档") from exc
    if not os.path.exists(expected):
        stderr = (result.stderr or b"").decode("utf-8", "replace").strip()
        raise RuntimeError(
            f"LibreOffice 转换失败（{os.path.basename(source_path)} -> .{target_ext}）: {stderr[:300]}"
        )
    return expected


def legacy_bytes_to_ooxml(content: bytes, legacy_ext: str, ooxml_ext: str) -> bytes:
    """Convert in-memory legacy Office bytes to OOXML bytes."""
    work_dir = tempfile.mkdtemp(prefix="legacy_in_")
    try:
        staged = os.path.join(work_dir, f"document{legacy_ext}")
        with open(staged, "wb") as handle:
            handle.write(content)
        converted = convert_with_soffice(staged, ooxml_ext, work_dir)
        with open(converted, "rb") as handle:
            return handle.read()
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def ooxml_bytes_to_legacy(content: bytes, ooxml_ext: str, legacy_ext: str) -> bytes:
    """Convert in-memory OOXML output back to the legacy format."""
    work_dir = tempfile.mkdtemp(prefix="legacy_out_")
    try:
        staged = os.path.join(work_dir, f"document.{ooxml_ext.lstrip('.')}")
        with open(staged, "wb") as handle:
            handle.write(content)
        converted = convert_with_soffice(staged, legacy_ext, work_dir)
        with open(converted, "rb") as handle:
            return handle.read()
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
