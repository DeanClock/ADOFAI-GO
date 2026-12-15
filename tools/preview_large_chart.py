"""仅供离线合成窗口使用。下载、解压、入库均沿用实际业务代码。"""
from pathlib import Path
import tempfile
import zipfile


def install_sample(profile: Path):
    from adofai_publisher import workers
    from adofai_publisher.ui import main_window

    class Response:
        status_code = 200
        url = "https://example.invalid/sample.zip"

        def __init__(self):
            self.file = tempfile.TemporaryFile(dir=profile)
            block = bytes(1024 * 1024)
            with zipfile.ZipFile(self.file, "w") as archive:
                archive.writestr("main.adofai", '{"angleData":[0,90,180],"settings":{"song":"Large","bpm":180}}')
                for index in range(3):
                    with archive.open(f"sample-{index}.bin", "w") as stream:
                        for _ in range(180):
                            stream.write(block)
            self.headers = {"Content-Length": str(self.file.tell())}
            self.file.seek(0)

        def iter_content(self, chunk_size):
            while chunk := self.file.read(chunk_size):
                yield chunk

        def close(self):
            self.file.close()

    class OfflineLookup(workers.LevelLookup):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.session.get = lambda *a, **kw: Response()

    class SampleWorker(workers.ChartDownloadWorker):
        def run(self):
            if self.level.tuf_id != 840 or Path(self.dest_dir) != profile / "charts":
                self.failed.emit("仅允许向临时目录写入合成样本。")
                return
            super().run()

    workers.LevelLookup = OfflineLookup
    main_window.ChartDownloadWorker = SampleWorker
    return (SampleWorker,)
