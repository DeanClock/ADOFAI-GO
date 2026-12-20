"""在独立源码预览进程用内存数据替换网络 I/O，实际执行检查、下载、校验及进度逻辑。"""
from __future__ import annotations

import hashlib
import io
import json
import os
import random
import time
import zipfile

import requests


def install(profile, *, fallback):
    from adofai_publisher import cnb_http, self_update
    from adofai_publisher.cnb_manifest import package_url
    from adofai_publisher.download_transport import StreamingDownloadAdapter
    from adofai_publisher.workers import UpdateCheckWorker, UpdateDownloadWorker

    for name in (self_update.INSTALL_TARGET_ENV, self_update.RELEASE_FILE_ENV):
        os.environ.pop(name, None)
    self_update.download_dir = lambda: profile / "demo-updates"
    # 即使被误用，样本也不包含可运行的 Windows 程序。
    exe = b"ADOFAI GO synthetic update\n" + random.Random(180).randbytes(8 * 1024**2)
    exe_hash = hashlib.sha256(exe).hexdigest()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as output:
        output.writestr("ADOFAI GO.exe", exe)
        output.writestr("ADOFAI GO.exe.sha256", f"{exe_hash}  ADOFAI GO.exe\n")
        output.writestr("portable.txt", b"")
    data = archive.getvalue()
    version = "99.0.0"
    notes = ("离线演示。国内源暂不可用，将从模拟 GitHub 下载同版程序。" if fallback
             else "离线演示。点击下载可体验国内免登录更新，支持取消和重新下载。")
    manifest = dict(schema=1, version=version, notes=notes + "仅校验合成文件，不替换日用程序。",
                    sha256=hashlib.sha256(data).hexdigest(), size=len(data), exe_sha256=exe_hash)
    target = "https://asset.cnb.cool/demo.zip"
    github = f"https://github.com/DeanClock/ADOFAI-GO/releases/download/v{version}/ADOFAI-GO-v{version}.exe"

    class SlowBody(io.BytesIO):
        def read(self, size=-1):
            time.sleep(0.12)
            return super().read(size)

    def send(adapter, request, **kwargs):
        adapter.check()
        response = requests.Response()
        response.request = request
        response.status_code = 200
        response.url = request.url
        if request.url == cnb_http.MANIFEST_URL:
            response.raw = io.BytesIO(json.dumps(manifest).encode())
        elif request.url == package_url(version):
            response.status_code = 503 if fallback else 302
            response.headers["Location"] = target
            response.raw = io.BytesIO()
        elif request.url in (github, target):
            binary = exe if request.url == github else data
            response.headers["Content-Length"] = str(len(binary))
            response.raw = SlowBody(binary)
        else:
            raise requests.ConnectionError("离线预览拒绝外部地址")
        return response

    def blocked(*args, **kwargs):
        raise requests.ConnectionError("离线预览仅支持默认更新仓库")

    StreamingDownloadAdapter.send = send
    requests.adapters.HTTPAdapter.send = blocked
    return UpdateCheckWorker, UpdateDownloadWorker
