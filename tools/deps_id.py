"""打包時算出「這次用到的套件版本」的代號，寫進 _internal 資料夾的 deps_id.txt。
代號一樣 = Python 和所有套件的版本都一樣 → _internal 資料夾不用換，更新只要下載 RoBot.exe 那一小包。
用法：python tools/deps_id.py <輸出檔>"""
import hashlib
import os
import subprocess
import sys

freeze = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True).stdout
lines = sorted(x.strip() for x in freeze.splitlines() if x.strip())
h = hashlib.sha256((sys.version + "\n" + "\n".join(lines)).encode("utf-8"))
# 打包的指令改了（多收哪些檔案進 _internal）也要算進去：改過就當成套件變了，下載完整包
wf = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github", "workflows", "release.yml")
if os.path.exists(wf):
    with open(wf, "rb") as f:
        h.update(f.read().replace(b"\r\n", b"\n"))
dep = h.hexdigest()[:12]
if len(sys.argv) > 1:
    with open(sys.argv[1], "w", encoding="ascii") as f:
        f.write(dep)
print(dep)
