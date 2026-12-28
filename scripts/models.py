"""Download only content-addressed non-generative model data, no remote code."""
import hashlib, os, urllib.request
from pathlib import Path
ROOT=Path(os.environ["LOCALAPPDATA"])/"WorkspaceAI/models"
PINS={
"embed": ("all-MiniLM-L6-v2","751bff37182d3f1213fa05d7196b954e230abad9",
"afdb6f1a0e45b715d0bb9b11772f032c399babd23bfc31fed1c170afc848bdb1","c17ed520ed8438736732a54957a69306b8822215"),
"rank": ("ms-marco-MiniLM-L-6-v2","a09144355adeed5f58c8ed011d209bf8ee5a1fec",
"e9d8ebf845c413e981c175bfe49a3bfa9b3dcce2a3ba54875ee5df5a58639fbe","688882a79f44442ddc1f60d70334a7ff5df0fb47")}


def verify(key, download=False):
    name,commit,sha,blob=PINS[key]
    folder=ROOT/key
    if download:
        folder.mkdir(parents=True,exist_ok=True)
    for filename in ("onnx/model_quantized.onnx","tokenizer.json"):
        path=folder/Path(filename).name
        if not path.exists() and download:
            url=f"https://huggingface.co/Xenova/{name}/resolve/{commit}/{filename}"
            with urllib.request.urlopen(url,timeout=90) as f:
                data=f.read(25000000)
        else:
            data=path.read_bytes()
        good=(hashlib.sha256(data).hexdigest()==sha if filename.endswith("onnx") else
              hashlib.sha1(f"blob {len(data)}\0".encode()+data).hexdigest()==blob)
        if not good:
            raise ValueError("Digest mismatch: "+filename)
        if not path.exists():
            with path.open("xb") as f:
                f.write(data)
    return folder


if __name__=="__main__":
    for k in PINS:
        print(verify(k, True))
