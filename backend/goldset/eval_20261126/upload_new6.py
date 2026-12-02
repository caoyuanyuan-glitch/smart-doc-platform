#!/usr/bin/env python3
"""上传新增 6 份送审件到平台，保存 doc_id 映射。"""
import json, os, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
API = "http://127.0.0.1:8000/api"
T = open(os.path.join(HERE, "token.txt"), encoding="utf-8").read().strip()
HDR = {"Authorization": "Bearer " + T}

BASE = r"C:/MyFileAudit/caoyuanyuan/智能技术文档平台优化/待审核文件-落地"
B1000 = BASE + "/【说明书审核】B1000 ECR4.0变更，NMPA中文、RUO中文、CE-IVDR和CE-RUO 英文说明书R01稿，请帮忙审核，并于下周一（11月30日）前反馈意见"
FILES = [
    B1000 + "/H-020-000892-00 STP-B1000 分杯处理系统产品说明书_中文_IVD_WH R01.pdf",
    B1000 + "/H-020-000954-00 STP-B1000RS 分杯处理系统产品说明书_中文_RUO_WH R01.pdf",
    B1000 + "/H-020-000956-00 STP-B1000 Sample Transfer Processing System User Manual_English_IVDR_WH R01.pdf",
    B1000 + "/H-020-000957-00 STP-B1000RS Sample Transfer Processing System User Manual_English_RUO_WH R01.pdf",
    BASE + "/alphaCube_BioXpert_Product_Manual_EN.docx",
    BASE + "/H-020-001316-00 Gene+GIN8Pro 全自动测序文库制备系统产品说明书_中文_RUO_OEM_V1.0.pdf",
]


def upload(path):
    import uuid
    name = os.path.basename(path)
    boundary = "----wb" + uuid.uuid4().hex
    with open(path, "rb") as f:
        data = f.read()
    body = (
        ("--" + boundary + "\r\n"
         + 'Content-Disposition: form-data; name="file"; filename="' + name + '"\r\n'
         + "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8")
        + data
        + ("\r\n--" + boundary + "--\r\n").encode("utf-8")
    )
    req = urllib.request.Request(
        API + "/documents/upload/", data=body, method="POST",
        headers={**HDR, "Content-Type": "multipart/form-data; boundary=" + boundary},
    )
    with urllib.request.urlopen(req, timeout=600) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


out = []
for p in FILES:
    name = os.path.basename(p)
    print("UPLOAD", name[:60], flush=True)
    try:
        d = upload(p)
        rec = {"name": name, "doc_id": d.get("id"), "status": "ok", "final_status": ""}
        print("  doc_id", d.get("id"), flush=True)
    except Exception as e:
        rec = {"name": name, "doc_id": None, "status": "error", "error": str(e)[:300]}
        print("  ERR", str(e)[:200], flush=True)
    out.append(rec)
    json.dump(out, open(os.path.join(HERE, "upload_new6_map.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)

print("DONE", flush=True)
