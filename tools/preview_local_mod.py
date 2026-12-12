"""使用项目自带的托管 DLL 作为静态检查样本，验收进程不加载或执行 DLL。"""
import json
from pathlib import Path
import zipfile


def create_samples(profile: Path) -> Path:
    samples = profile / "验收样本"
    folder = samples / "文件夹示例"
    folder.mkdir(parents=True)
    dll = Path(__file__).resolve().parents[1] / "bridge_mod" / "bin" / "ADOFAIGOBridge.dll"
    info = {
        "Id": "FolderDemo", "DisplayName": "文件夹示例", "Version": "1.0.0",
        "AssemblyName": dll.name, "EntryMethod": "ADOFAIGOBridge.Main.Load",
    }
    (folder / "Info.json").write_text(json.dumps(info), encoding="utf-8-sig")
    (folder / dll.name).write_bytes(dll.read_bytes())
    info.update(Id="ZipDemo", DisplayName="压缩包示例")
    with zipfile.ZipFile(samples / "压缩包示例.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Example/Info.json", json.dumps(info))
        archive.write(dll, "Example/" + dll.name)
    with zipfile.ZipFile(samples / "无效示例.zip", "w") as archive:
        archive.writestr("说明.txt", "没有 UMM 清单，应拒绝安装。")
    return samples
