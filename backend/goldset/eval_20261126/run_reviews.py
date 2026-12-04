#!/usr/bin/env python3
"""批量上传无批注 PDF、触发审核、轮询完成，输出 review_id 映射。"""
import glob, json, os, sys, time
import urllib.request, urllib.parse, urllib.error

BASE = r"C:/MyFileAudit/caoyuanyuan/智能技术文档平台优化/待审核文件-落地"
OUTDIR = os.path.dirname(os.path.abspath(__file__))
API = "http://127.0.0.1:8000/api"
TOKEN = open(r"C:/Users/caoyuanyuan/WorkBuddy/2026-11-19-15-32-43/smart-doc-platform/backend/goldset/eval_20261126/token.txt", encoding="utf-8").read().strip()
HDR = {"Authorization": "Bearer " + TOKEN}


def req(method, url, data=None, headers=None, timeout=120):
    h = dict(HDR)
    if headers:
        h.update(headers)
    r = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def multipart(filepath):
    boundary = "----sdpboundary20261126"
    name = os.path.basename(filepath)
    with open(filepath, "rb") as f:
        payload = f.read()
    body = (
        ("--" + boundary + "\r\n"
         'Content-Disposition: form-data; name="file"; filename="' + name + '"\r\n'
         "Content-Type: application/pdf\r\n\r\n").encode("utf-8")
        + payload
        + ("\r\n--" + boundary + "--\r\n").encode("utf-8")
    )
    return body, {"Content-Type": "multipart/form-data; boundary=" + boundary}


files = [f for f in glob.glob(BASE + "/*.pdf") if "Tina" not in os.path.basename(f)]
# 只跑有 Tina 配对的 6 个
keynums = ["001187", "001394", "001396", "001397", "001408", "001409"]
files = [f for f in files if any(k in os.path.basename(f) for k in keynums)]
files.sort()
print("to review:", len(files), flush=True)

results = []
for f in files:
    name = os.path.basename(f)
    print("UPLOAD", name, flush=True)
    body, ctype = multipart(f)
    up = req("POST", API + "/documents/upload/", data=body, headers=ctype, timeout=180)
    docid = up.get("id")
    print("  doc_id", docid, "stored_filename", up.get("filename", "")[:60], flush=True)
    rv = req("POST", API + "/review/%s?mode=hybrid" % docid, data=b"", timeout=180)
    rvid = rv.get("review_id")
    print("  review_id", rvid, flush=True)
    last = None
    for i in range(120):
        try:
            p = req("GET", API + "/review/%s/progress" % rvid, timeout=30)
        except Exception as e:
            print("  progress err", str(e)[:80], flush=True)
            time.sleep(5)
            continue
        st = p.get("status")
        if st != last:
            print("  ->", st, p.get("progress"), p.get("step", ""), flush=True)
            last = st
        if st in ("completed", "failed", "cancelled"):
            break
        time.sleep(5)
    results.append({
        "name": name,
        "doc_id": docid,
        "review_id": rvid,
        "final_status": st,
        "stored_filename": up.get("filename", ""),
    })
    with open(os.path.join(OUTDIR, "review_map.json"), "w", encoding="utf-8") as g:
        json.dump(results, g, ensure_ascii=False, indent=2)

print("DONE", flush=True)
