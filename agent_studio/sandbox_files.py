"""Exchange explicitly named files over container stdio, never a shared mount."""

import base64
import json
from pathlib import Path

from . import code_executor
from .workspace_files import FORMATS, MAX_TEXT, MAX_TRANSFER

# Sent to the isolated interpreter along with data encoded as ASCII.
BOOT = r"""
import sys, os, subprocess, tempfile, base64, json
from pathlib import Path
decode=base64.b64decode
encode=lambda b:base64.b64encode(b).decode('ascii')
os.mkdir('job')
os.chdir('job')
for key,value in files.items():
    path=Path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(decode(value))
for key in outputs:
    Path(key).parent.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
    status=subprocess.call([sys.executable,'-I','-B','-u','-X','utf8','./'+script],
                           stdin=subprocess.DEVNULL,stdout=out,stderr=err)
    out.seek(0)
    err.seek(0)
    stdout=out.read(32769)
    stderr=err.read(32769)
result={'exit_code':status,'stdout':encode(stdout),'stderr':encode(stderr),'files':{}}
if not status and len(stdout)+len(stderr)<=32768:
    left=8388608
    for key in outputs:
        path=Path(key)
        if (not path.is_file() or any(p.is_symlink() for p in (path,*path.parents))
                or path.stat().st_nlink!=1 or path.stat().st_size>left):
            result['error']=key
            break
        data=path.read_bytes()
        left-=len(data)
        result['files'][key]=encode(data)
print(json.dumps(result))
"""


def encode(script, code, inputs, outputs):
    files = {
        k: base64.b64encode(v).decode("ascii") for k, v in {script: code.encode(), **inputs}.items()
    }
    return f"files={ascii(files)}\nscript={ascii(script)}\noutputs={ascii(outputs)}\n" + BOOT


def decode(report, outputs):
    if not report["success"]:
        raise ValueError("文件传输或沙箱启动失败，请检查脚本、输入文件和内存限制。")
    try:
        packet = json.loads(report["stdout"])
        status = packet["exit_code"]
        out, err = (base64.b64decode(packet[key], validate=True) for key in ("stdout", "stderr"))
        if type(status) is not int:
            raise ValueError
        if len(out) + len(err) > code_executor.OUTPUT:
            raise OverflowError
        result = {
            "success": status == 0,
            "exit_code": status,
            "stdout": out.decode("utf8", "replace"),
            "stderr": err.decode("utf8", "replace"),
        }
        if status:
            return result, {}
        if (
            packet.get("error")
            or not isinstance(packet["files"], dict)
            or set(packet["files"]) != set(outputs)
        ):
            raise ValueError
        files = {key: base64.b64decode(packet["files"][key], validate=True) for key in outputs}
        if sum(map(len, files.values())) > MAX_TRANSFER:
            raise ValueError
        for key, data in files.items():
            if Path(key).suffix.lower() in FORMATS:
                if len(data) > MAX_TEXT or b"\0" in data:
                    raise ValueError
                data.decode("utf-8-sig")
    except (KeyError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError("产物缺失、格式无效或超限，请检查 outputs 路径及生成代码后重试。") from exc
    if files:
        result["staged"] = list(files)
        result["next"] = "逐个调用 export_artifacts 保存到工作区。"
    return result, files
