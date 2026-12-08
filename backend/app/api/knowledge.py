from fastapi import APIRouter, Depends, HTTPException, File, UploadFile, Form
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import List, Optional
import os
import mimetypes
import docx2txt
import csv
import tempfile
from app.database import get_db
from app.crud.knowledge import (
    get_folder, get_folder_tree, get_folder_files, get_subfolders, create_folder, update_folder, delete_folder,
    create_file, get_file, delete_file, move_folder, move_file
)
from app.schemas.knowledge import FolderCreate, FolderUpdate, FolderMove, FileMove, FileContentRequest, FilePermissionRequest
from app.models.knowledge import Folder, KnowledgeFile
from app.models.user import User
from app.schemas.user import UserOut
from app.api.auth import get_current_active_user, require_admin
from app.utils.file_utils import read_file_safe
from app.utils.runtime_paths import runtime_knowledge_dir
from app.api.translation import persist_memory_library_seed_if_needed
from app.utils.knowledge_usage import (
    VALID_MODULES,
    parse_beijing_day_range,
    query_usage_details,
    query_usage_summary,
)
from app.utils.knowledge_access import (
    ACTION_DELETE,
    ACTION_DOWNLOAD,
    ACTION_EDIT,
    ACTION_PREVIEW,
    ACTION_READ,
    effective_folder_actions,
    filter_tree_nodes,
    list_folder_grant_items,
    replace_folder_grants,
    folder_grant_tree,
    list_user_grant_tree,
    replace_user_grants,
    visible_folder_actions,
)

PERMISSION_READ = "read"
PERMISSION_EDIT = "edit"
PERMISSION_DOWNLOAD = "download"
VALID_PERMISSIONS = {PERMISSION_READ, PERMISSION_EDIT, PERMISSION_DOWNLOAD}
VALID_EDIT_SCOPES = {"admin", "owner", "all"}


class FolderGrantItem(BaseModel):
    user_id: int
    actions: List[str] = []


class FolderGrantUpdate(BaseModel):
    grants: List[FolderGrantItem] = []


class UserFolderGrantItem(BaseModel):
    folder_id: int
    actions: List[str] = []


class UserFolderGrantUpdate(BaseModel):
    grants: List[UserFolderGrantItem] = []


def _is_admin(user) -> bool:
    return getattr(user, "role", None) == "admin"


def _folder_actions(db: Session, folder, current_user) -> set:
    return effective_folder_actions(db, folder, current_user)


def _can_access_folder(db: Session, folder, current_user) -> bool:
    return bool(_folder_actions(db, folder, current_user))


def _can_access_knowledge_file(db: Session, file, current_user) -> bool:
    if file is None:
        return False
    return _can_access_folder(db, getattr(file, "folder", None), current_user)


def _ensure_folder_visible(db: Session, folder, current_user):
    if not _can_see_folder(db, folder, current_user):
        raise HTTPException(status_code=404, detail="文件夹不存在")


def _can_see_folder(db: Session, folder, current_user) -> bool:
    if folder is None:
        return False
    if _is_admin(current_user):
        return True
    return folder.id in visible_folder_actions(db, current_user)


def _ensure_folder_action(db: Session, folder, current_user, action: str):
    actions = _folder_actions(db, folder, current_user)
    if not actions:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    if action not in actions:
        raise HTTPException(status_code=403, detail="没有该文件夹的操作权限")


def _ensure_can_mutate_folder(db: Session, folder, current_user, *, creating_root=False):
    if creating_root:
        if not _is_admin(current_user):
            raise HTTPException(status_code=403, detail="仅管理员可新建根文件夹")
        return
    _ensure_folder_action(db, folder, current_user, ACTION_EDIT)


def _folder_has_visible_content(db: Session, folder, current_user) -> bool:
    return _can_see_folder(db, folder, current_user)


def _require_knowledge_file_access(db: Session, file_id: int, current_user: UserOut, action: str = ACTION_READ):
    file = get_file(db, file_id)
    if not file:
        raise HTTPException(status_code=404, detail="文件不存在")
    actions = _folder_actions(db, getattr(file, "folder", None), current_user)
    if not actions:
        raise HTTPException(status_code=404, detail="文件不存在")
    if action not in actions:
        raise HTTPException(status_code=403, detail="没有该文件的操作权限")
    return file


def _build_visible_tree_nodes(db: Session, nodes, current_user: UserOut):
    return filter_tree_nodes(nodes, visible_folder_actions(db, current_user))


def _build_visible_folder_payload(db: Session, folder: Folder, current_user: UserOut):
    folder_actions = sorted(_folder_actions(db, folder, current_user))
    visible = visible_folder_actions(db, current_user)
    subfolders = []
    for child in folder.children:
        if child.id not in visible:
            continue
        subfolders.append({
            "id": child.id,
            "name": child.name,
            "parent_id": child.parent_id,
            "created_by": child.created_by,
            "created_at": child.created_at,
            "updated_at": child.updated_at,
            "actions": sorted(visible.get(child.id) or []),
        })

    files = []
    if ACTION_READ in folder_actions:
        for file in folder.files:
            files.append({
                "id": file.id,
                "name": file.name,
                "filename": file.filename,
                "file_path": file.file_path,
                "file_size": file.file_size,
                "file_type": file.file_type,
                "permission": file.permission or "edit",
                "edit_scope": file.edit_scope or "all",
                "folder_id": file.folder_id,
                "created_by": file.created_by,
                "created_at": file.created_at,
                "updated_at": file.updated_at,
            })

    return {
        "folder": {
            "id": folder.id,
            "name": folder.name,
            "parent_id": folder.parent_id,
            "created_at": folder.created_at.isoformat() if folder.created_at else None,
            "actions": folder_actions,
        },
        "subfolders": subfolders,
        "files": files,
    }

router = APIRouter(dependencies=[Depends(get_current_active_user)])

UPLOAD_DIR = str(runtime_knowledge_dir())


def _format_tabular_preview(rows, max_rows: int = 20, max_columns: int = 12) -> str:
    limited_rows = rows[:max_rows]
    normalized_rows = []
    for row in limited_rows:
        current_row = []
        for cell in list(row)[:max_columns]:
            current_row.append("" if cell is None else str(cell).strip())
        normalized_rows.append(current_row)

    if not normalized_rows:
        return "(表格内容为空)"

    output = []
    for row in normalized_rows:
        output.append("\t".join(row))

    if len(rows) > max_rows:
        output.append(f"... 已截断，仅预览前 {max_rows} 行")

    return "\n".join(output)


def _preview_excel_file(file_path: str) -> str:
    from openpyxl import load_workbook

    workbook = load_workbook(file_path, read_only=True, data_only=True)
    try:
        worksheet = workbook.active
        rows = list(worksheet.iter_rows(values_only=True))
        sheet_name = worksheet.title or "Sheet1"
        body = _format_tabular_preview(rows)
        return f"工作表: {sheet_name}\n\n{body}"
    finally:
        workbook.close()


def _preview_csv_file(file_path: str) -> str:
    content = read_file_safe(file_path)
    reader = csv.reader(content.splitlines())
    rows = list(reader)
    return _format_tabular_preview(rows)


def _collect_descendant_ids(folder):
    ids = set()
    for child in folder.children:
        ids.add(child.id)
        ids.update(_collect_descendant_ids(child))
    return ids

@router.get("/tree")
async def get_knowledge_tree(
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    tree = get_folder_tree(db, None)
    return _build_visible_tree_nodes(db, tree, current_user)

@router.get("/folders/{folder_id}")
async def get_folder_content(
    folder_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    folder = get_folder(db, folder_id)
    if not folder:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    if not _folder_has_visible_content(db, folder, current_user):
        raise HTTPException(status_code=404, detail="文件夹不存在")
    return _build_visible_folder_payload(db, folder, current_user)

@router.post("/folders", response_model=dict)
async def create_new_folder(
    folder: FolderCreate,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_active_user)
):
    parent = get_folder(db, folder.parent_id) if folder.parent_id else None
    if folder.parent_id and not parent:
        raise HTTPException(status_code=404, detail="父文件夹不存在")
    _ensure_can_mutate_folder(db, parent, current_user, creating_root=folder.parent_id is None)
    db_folder = create_folder(db, folder, current_user.id)
    return {"message": "文件夹创建成功", "id": db_folder.id}

@router.put("/folders/{folder_id}")
async def update_folder_name(
    folder_id: int,
    folder_update: FolderUpdate,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_active_user)
):
    folder = get_folder(db, folder_id)
    if not folder:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    _ensure_can_mutate_folder(db, folder, current_user)
    if not folder_update.name:
        raise HTTPException(status_code=400, detail="文件夹名称不能为空")
    
    folder = update_folder(db, folder_id, folder_update.name)
    
    return {"message": "文件夹重命名成功"}


@router.put("/folders/{folder_id}/move")
async def move_folder_to_target(
    folder_id: int,
    folder_move: FolderMove,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_active_user)
):
    folder = get_folder(db, folder_id)
    if not folder:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    _ensure_can_mutate_folder(db, folder, current_user)

    target_parent_id = folder_move.parent_id
    if target_parent_id == folder.id:
        raise HTTPException(status_code=400, detail="不能移动到当前文件夹自身")

    if target_parent_id is not None:
        target_folder = get_folder(db, target_parent_id)
        if not target_folder:
            raise HTTPException(status_code=404, detail="目标文件夹不存在")
        _ensure_folder_action(db, target_folder, current_user, ACTION_EDIT)

        descendant_ids = _collect_descendant_ids(folder)
        if target_parent_id in descendant_ids:
            raise HTTPException(status_code=400, detail="不能移动到当前文件夹的子文件夹中")
    elif not _is_admin(current_user):
        raise HTTPException(status_code=403, detail="仅管理员可将文件夹移动到根目录")

    move_folder(db, folder_id, target_parent_id)
    return {"message": "文件夹移动完成", "id": folder_id, "parent_id": target_parent_id}


@router.put("/folders/{folder_id}/permission")
async def update_folder_permission(
    folder_id: int,
    req: FilePermissionRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_admin)
):
    folder = get_folder(db, folder_id)
    if not folder:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    if req.permission is not None and req.permission not in VALID_PERMISSIONS:
        raise HTTPException(status_code=400, detail=f"无效的权限值，合法值：{', '.join(VALID_PERMISSIONS)}")
    if req.edit_scope is not None and req.edit_scope not in VALID_EDIT_SCOPES:
        raise HTTPException(status_code=400, detail=f"无效的操作者范围，合法值：{', '.join(VALID_EDIT_SCOPES)}")

    folder_ids = {folder.id}
    folder_ids.update(_collect_descendant_ids(folder))
    files = db.query(KnowledgeFile).filter(KnowledgeFile.folder_id.in_(folder_ids)).all()
    for file in files:
        if req.permission is not None:
            file.permission = req.permission
        if req.edit_scope is not None:
            file.edit_scope = req.edit_scope
    db.commit()

    return {
        "message": "权限更新成功",
        "updated_count": len(files),
        "permission": req.permission,
        "edit_scope": req.edit_scope,
    }


@router.get("/folders/{folder_id}/grants")
async def get_folder_grants(
    folder_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(require_admin),
):
    folder = get_folder(db, folder_id)
    if not folder:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    return {
        "folder_id": folder.id,
        "folder_name": folder.name,
        "items": list_folder_grant_items(db, folder.id),
    }


@router.put("/folders/{folder_id}/grants")
async def update_folder_grants(
    folder_id: int,
    req: FolderGrantUpdate,
    db: Session = Depends(get_db),
    current_user = Depends(require_admin),
):
    folder = get_folder(db, folder_id)
    if not folder:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    payload = [{"user_id": item.user_id, "actions": item.actions} for item in req.grants]
    replace_folder_grants(db, folder.id, payload, current_user.id)
    return {
        "message": "权限已保存",
        "folder_id": folder.id,
        "items": list_folder_grant_items(db, folder.id),
    }


@router.get("/grant-tree")
async def get_grant_tree(
    db: Session = Depends(get_db),
    current_user = Depends(require_admin),
):
    return {"folders": folder_grant_tree(db)}


@router.get("/users/{user_id}/grants")
async def get_user_folder_grants(
    user_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    return {
        "user_id": user.id,
        "username": user.username,
        "role": user.role,
        "folders": list_user_grant_tree(db, user.id),
    }


@router.put("/users/{user_id}/grants")
async def update_user_folder_grants(
    user_id: int,
    req: UserFolderGrantUpdate,
    db: Session = Depends(get_db),
    current_user = Depends(require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    payload = [{"folder_id": item.folder_id, "actions": item.actions} for item in req.grants]
    replace_user_grants(db, user.id, payload, current_user.id)
    return {
        "message": "权限已保存",
        "user_id": user.id,
        "folders": list_user_grant_tree(db, user.id),
    }

@router.delete("/folders/{folder_id}")
async def delete_folder_by_id(
    folder_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_active_user)
):
    folder = get_folder(db, folder_id)
    if not folder:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    _ensure_folder_action(db, folder, current_user, ACTION_DELETE)
    
    for file in folder.files:
        if os.path.exists(file.file_path):
            os.remove(file.file_path)
    
    delete_folder(db, folder_id)
    return {"message": "文件夹删除成功"}

@router.post("/folders/{folder_id}/files/upload")
async def upload_file_to_folder(
    folder_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user = Depends(get_current_active_user)
):
    if not os.path.exists(UPLOAD_DIR):
        os.makedirs(UPLOAD_DIR)
    
    folder = get_folder(db, folder_id) if folder_id else None
    if folder_id and not folder:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    _ensure_can_mutate_folder(db, folder, current_user, creating_root=not folder_id)
    
    file_extension = os.path.splitext(file.filename)[1] if file.filename else ""
    import uuid
    unique_filename = f"{uuid.uuid4()}{file_extension}"
    file_path = os.path.join(UPLOAD_DIR, unique_filename)
    
    content = await file.read()
    with open(file_path, "wb") as buffer:
        buffer.write(content)
    
    file_size = os.path.getsize(file_path)
    file_type = file_extension[1:] if file_extension else "unknown"
    
    from app.schemas.knowledge import FileCreate
    file_data = FileCreate(
        name=file.filename or "unknown",
        folder_id=folder_id if folder_id else None
    )
    
    db_file = create_file(
        db=db,
        file=file_data,
        file_path=file_path,
        filename=file.filename or "unknown",
        file_size=file_size,
        file_type=file_type,
        created_by=current_user.id
    )

    # 正文快照入库：runtime 知识目录文件级 ACL 可能拒绝读取，
    # 审核依据统一取数层优先读 DB 正文，物理文件只作回退。
    try:
        from app.review_engine.knowledge_content import extract_text_from_bytes
        snapshot = extract_text_from_bytes(content, file.filename or "")
        if snapshot:
            db_file.content = snapshot
            db.commit()
            db.refresh(db_file)
    except Exception as exc:
        print(f"[知识库] 正文快照抽取失败 {file.filename}: {exc}")

    db_file.folder = folder
    persist_memory_library_seed_if_needed(db_file)

    return {"message": "文件上传成功", "id": db_file.id}

@router.get("/files/{file_id}")
async def get_file_info(
    file_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    file = _require_knowledge_file_access(db, file_id, current_user)
    
    return {
        "id": file.id,
        "name": file.name,
        "filename": file.filename,
        "file_path": file.file_path,
        "file_size": file.file_size,
        "file_type": file.file_type,
        "folder_id": file.folder_id,
        "permission": file.permission or "edit",
        "edit_scope": file.edit_scope or "all",
        "created_at": file.created_at.isoformat() if file.created_at else None
    }


@router.put("/files/{file_id}/move")
async def move_file_to_target(
    file_id: int,
    file_move: FileMove,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_active_user)
):
    file = get_file(db, file_id)
    if not file:
        raise HTTPException(status_code=404, detail="文件不存在")
    if not _can_access_knowledge_file(db, file, current_user):
        raise HTTPException(status_code=404, detail="文件不存在")
    target_folder = get_folder(db, file_move.folder_id)
    if not target_folder:
        raise HTTPException(status_code=404, detail="目标文件夹不存在")
    _ensure_folder_action(db, file.folder, current_user, ACTION_EDIT)
    _ensure_folder_action(db, target_folder, current_user, ACTION_EDIT)

    move_file(db, file_id, file_move.folder_id)
    moved_file = get_file(db, file_id)
    if moved_file is not None:
        moved_file.folder = target_folder
        persist_memory_library_seed_if_needed(moved_file)
    return {"message": "文件移动完成", "id": file_id, "folder_id": file_move.folder_id}

@router.get("/files/{file_id}/download")
async def download_file(
    file_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    file = _require_knowledge_file_access(db, file_id, current_user, action=ACTION_DOWNLOAD)
    
    if not os.path.exists(file.file_path):
        raise HTTPException(status_code=404, detail="服务器文件不存在")
    
    return FileResponse(
        path=file.file_path,
        filename=file.filename,
        media_type="application/octet-stream"
    )

@router.get("/files/{file_id}/preview")
async def preview_file(
    file_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    file = _require_knowledge_file_access(db, file_id, current_user, action=ACTION_PREVIEW)
    
    if not os.path.exists(file.file_path):
        raise HTTPException(status_code=404, detail="服务器文件不存在")
    
    file_type = file.file_type.lower()
    
    # Text-based files - return raw content for syntax highlighting
    if file_type in ["txt", "md", "markdown", "json", "xml", "html", "css", "js", "py", "java", "c", "cpp", "h", "go", "rs"]:
        try:
            content = read_file_safe(file.file_path)
            return {"content": content, "type": "text", "file_name": file.filename}
        except Exception as e:
            return {"content": f"文件解析失败: {str(e)}", "type": "error", "file_name": file.filename}
    
    # Images - return direct URL
    elif file_type in ["jpg", "jpeg", "png", "gif", "bmp", "svg", "webp"]:
        return {"file_path": f"/api/knowledge/files/{file_id}/raw", "type": "image", "file_name": file.filename}
    
    # PDF - extract text and return as plain text
    elif file_type == "pdf":
        try:
            from PyPDF2 import PdfReader
            reader = PdfReader(file.file_path)
            content = "\n".join([page.extract_text() or "" for page in reader.pages])
            if not content.strip():
                content = "(PDF 文件内容为空或无法提取文字)"
            return {"content": content, "type": "text", "file_name": file.filename}
        except Exception as e:
            return {"content": f"PDF 解析失败: {str(e)}", "type": "error", "file_name": file.filename}
    
    # DOCX - extract text and return as plain text
    elif file_type == "docx":
        try:
            content = docx2txt.process(file.file_path)
            if not content or not content.strip():
                content = "(DOCX 文件内容为空或无法提取文字)"
            return {"content": content, "type": "text", "file_name": file.filename}
        except Exception as e:
            return {"content": f"DOCX 解析失败: {str(e)}", "type": "error", "file_name": file.filename}

    # Excel / CSV - extract first sheet or rows as plain text table preview
    elif file_type in ["xlsx", "xlsm", "xltx", "xltm"]:
        try:
            content = _preview_excel_file(file.file_path)
            return {"content": content, "type": "text", "file_name": file.filename}
        except Exception as e:
            return {"content": f"Excel 解析失败: {str(e)}", "type": "error", "file_name": file.filename}

    elif file_type == "csv":
        try:
            content = _preview_csv_file(file.file_path)
            return {"content": content, "type": "text", "file_name": file.filename}
        except Exception as e:
            return {"content": f"CSV 解析失败: {str(e)}", "type": "error", "file_name": file.filename}
    
    else:
        return {"content": "此文件类型不支持在线预览，请下载后查看", "type": "unsupported", "file_name": file.filename}

@router.get("/files/{file_id}/raw")
async def get_raw_file(
    file_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """Return raw file for direct browser preview"""
    file = _require_knowledge_file_access(db, file_id, current_user, action=ACTION_PREVIEW)
    
    if not os.path.exists(file.file_path):
        raise HTTPException(status_code=404, detail="服务器文件不存在")
    
    media_type = mimetypes.guess_type(file.file_path)[0] or "application/octet-stream"
    
    return FileResponse(
        path=file.file_path,
        filename=file.filename,
        media_type=media_type
    )

class FileContentRequest(BaseModel):
    content: str

@router.get("/files/{file_id}/content")
async def get_file_content(
    file_id: int,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_active_user),
):
    """获取文件可编辑的文本内容"""
    file = _require_knowledge_file_access(db, file_id, current_user, action=ACTION_EDIT)
    if not os.path.exists(file.file_path):
        raise HTTPException(status_code=404, detail="服务器文件不存在")

    ext = os.path.splitext(file.file_path)[1].lower()
    try:
        if ext == '.md':
            content = read_file_safe(file.file_path)
        elif ext == '.docx':
            from docx import Document
            doc = Document(file.file_path)
            content = '\n'.join(p.text for p in doc.paragraphs)
        elif ext == '.xlsx':
            from openpyxl import load_workbook
            wb = load_workbook(file.file_path, data_only=True)
            ws = wb.active
            rows = []
            for row in ws.iter_rows(values_only=True):
                rows.append('\t'.join(str(c) if c is not None else '' for c in row))
            content = '\n'.join(rows)
            wb.close()
        else:
            raise HTTPException(status_code=400, detail=f"不支持编辑的文件类型: {ext}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取文件失败: {str(e)}")

    return {"filename": file.filename, "content": content, "type": ext}

@router.put("/files/{file_id}/content")
async def update_file_content(
    file_id: int,
    req: FileContentRequest,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_active_user)
):
    """保存编辑后的文件内容"""
    file = _require_knowledge_file_access(db, file_id, current_user, action=ACTION_EDIT)
    if not os.path.exists(file.file_path):
        raise HTTPException(status_code=404, detail="服务器文件不存在")

    ext = os.path.splitext(file.file_path)[1].lower()
    try:
        if ext == '.md':
            with open(file.file_path, 'w', encoding='utf-8') as f:
                f.write(req.content)
        elif ext == '.docx':
            from docx import Document
            doc = Document(file.file_path)
            # 清空现有段落
            for p in doc.paragraphs:
                p.clear()
            # 写入新内容（每行一个段落）
            lines = req.content.split('\n')
            # 第一个段落复用，其余追加
            for i, line in enumerate(lines):
                if i == 0:
                    doc.paragraphs[0].text = line
                else:
                    doc.add_paragraph(line)
            # 删除多余的原始段落
            while len(doc.paragraphs) > len(lines):
                p = doc.paragraphs[-1]._element
                p.getparent().remove(p)
            with tempfile.NamedTemporaryFile(delete=False, suffix='.docx') as tmp:
                doc.save(tmp.name)
            os.replace(tmp.name, file.file_path)
        elif ext == '.xlsx':
            from openpyxl import Workbook
            wb = Workbook()
            ws = wb.active
            for row in req.content.split('\n'):
                cells = row.split('\t')
                ws.append(cells)
            with tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx') as tmp:
                wb.save(tmp.name)
            wb.close()
            os.replace(tmp.name, file.file_path)
        else:
            raise HTTPException(status_code=400, detail=f"不支持编辑的文件类型: {ext}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"保存文件失败: {str(e)}")

    # 更新文件大小
    new_size = os.path.getsize(file.file_path) if os.path.exists(file.file_path) else 0
    db.query(KnowledgeFile).filter(KnowledgeFile.id == file_id).update({"file_size": new_size})
    db.commit()

    # 正文快照同步：编辑后审核依据要立刻反映新内容。
    # 物理文件写入可能因 ACL 失败（写入可、读取不可），此时以请求内容为准。
    try:
        from app.review_engine.knowledge_content import extract_text_from_bytes
        snapshot = ""
        if ext == '.md':
            snapshot = req.content
        else:
            try:
                with open(file.file_path, 'rb') as raw_file:
                    snapshot = extract_text_from_bytes(raw_file.read(), file.name or "")
            except Exception:
                snapshot = ""
        if snapshot:
            db.query(KnowledgeFile).filter(KnowledgeFile.id == file_id).update({"content": snapshot})
            db.commit()
    except Exception as exc:
        print(f"[知识库] 正文快照同步失败 file_id={file_id}: {exc}")

    persist_memory_library_seed_if_needed(file)
    return {"message": "保存成功", "file_size": new_size}

@router.put("/files/{file_id}/permission")
async def update_file_permission(
    file_id: int,
    req: FilePermissionRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_admin)
):
    file = get_file(db, file_id)
    if not file:
        raise HTTPException(status_code=404, detail="文件不存在")
    if req.permission is not None and req.permission not in VALID_PERMISSIONS:
        raise HTTPException(status_code=400, detail=f"无效的权限值，合法值：{', '.join(VALID_PERMISSIONS)}")
    update_data = {}
    if req.permission is not None:
        update_data["permission"] = req.permission
    if req.edit_scope is not None:
        if req.edit_scope not in VALID_EDIT_SCOPES:
            raise HTTPException(status_code=400, detail=f"无效的操作者范围，合法值：{', '.join(VALID_EDIT_SCOPES)}")
        update_data["edit_scope"] = req.edit_scope
    if update_data:
        db.query(KnowledgeFile).filter(KnowledgeFile.id == file_id).update(update_data)
        db.commit()
    return {"message": "权限更新成功", "permission": file.permission, "edit_scope": file.edit_scope}

@router.delete("/files/{file_id}")
async def delete_file_by_id(
    file_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(get_current_active_user)
):
    file = get_file(db, file_id)
    if not file:
        raise HTTPException(status_code=404, detail="文件不存在")
    _require_knowledge_file_access(db, file_id, current_user, action=ACTION_DELETE)
    
    if os.path.exists(file.file_path):
        os.remove(file.file_path)
    
    delete_file(db, file_id)
    return {"message": "文件删除成功"}


@router.post("/export-seed")
async def export_knowledge_to_seed(
    current_user = Depends(require_admin)
):
    """将知识库导出到种子目录，用于 Git 提交后团队共享"""
    from seed.knowledge_seed import export_kb_to_seed
    try:
        stats = export_kb_to_seed()
        return {
            "message": "知识库已导出到 seed/knowledge/ 目录，请执行 git add/commit/push 分享给团队",
            "copied": stats["copied"],
            "missing": stats["missing"],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"导出失败: {str(e)}")


def _parse_usage_filters(module: Optional[str], start: Optional[str], end: Optional[str]):
    if module and module not in VALID_MODULES:
        raise HTTPException(status_code=400, detail="无效的调用模块")
    try:
        start_dt, end_dt = parse_beijing_day_range(start, end)
    except ValueError:
        raise HTTPException(status_code=400, detail="日期格式需为 YYYY-MM-DD")
    return module, start_dt, end_dt


@router.get("/usage/summary")
async def get_knowledge_usage_summary(
    module: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    q: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(require_admin),
):
    module, start_dt, end_dt = _parse_usage_filters(module, start, end)
    return query_usage_summary(db, module=module, start=start_dt, end=end_dt, keyword=q)


@router.get("/usage/files/{file_id}")
async def get_knowledge_usage_file_details(
    file_id: int,
    module: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    offset: int = 0,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(require_admin),
):
    module, start_dt, end_dt = _parse_usage_filters(module, start, end)
    limit = min(max(limit, 1), 200)
    offset = max(offset, 0)
    return query_usage_details(
        db,
        file_id,
        module=module,
        start=start_dt,
        end=end_dt,
        offset=offset,
        limit=limit,
    )
from typing import List, Optional
from typing import List, Optional
