"""Materialize the exact Windows packages, firmware, history and documents for this tag."""
from pathlib import Path
import shutil, subprocess, sys, tempfile, zlib

src=Path(__file__).resolve().parent
base=Path(sys.argv[1]).resolve()
target=Path(sys.argv[2]).resolve()
target.mkdir(parents=True,exist_ok=True)
for line in (src/"SHA256SUMS.txt").read_text().splitlines():
    _,name=line.split("  ",1)
    if name.startswith("RF3-Field-R") and name.endswith("Windows-x64.zip"):
        version=name.split("-")[2].lower()
        with tempfile.TemporaryDirectory() as tmp:
            area=Path(tmp)
            subprocess.run(["git","init","-q",str(area)],check=True)
            shutil.copyfile(base,area/"desktop.zip")
            patch=zlib.decompress((src/("desktop-"+version+".patch.zlib")).read_bytes())
            subprocess.run(["git","-C",str(area),"apply","--binary","--whitespace=nowarn","-"],input=patch,check=True)
            shutil.move(str(area/"desktop.zip"),str(target/name))
    elif name=="RF3_Field_Desktop_User_Manual.pdf":
        shutil.copyfile(src.parent/"docs/field"/name,target/name)
    elif name=="RF3-Field-Summary.csv":
        shutil.copyfile(src.parent/"docs/field/field-summary.csv",target/name)
    else:
        shutil.copyfile(src/name,target/name)
shutil.copyfile(src/"SHA256SUMS.txt",target/"SHA256SUMS.txt")
