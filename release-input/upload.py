"""Verify the immutable release inputs and the GitHub-reported file digests."""
import hashlib,json,os,subprocess,sys
from pathlib import Path
assets,tag,commit=Path(sys.argv[1]),sys.argv[2],sys.argv[3]
repo=os.environ["GITHUB_REPOSITORY"]
def gh(*params):
    return subprocess.check_output(["gh",*map(str,params)],text=True)
def state():
    release=json.loads(gh("release","view",tag,"--json","targetCommitish,isDraft,databaseId"))
    if release["targetCommitish"]!=commit:
        raise ValueError("Existing release targets a different commit")
    release["assets"]=json.loads(gh("api",f"repos/{repo}/releases/{release['databaseId']}/assets?per_page=100"))
    return release
before=state()
for file in sorted(assets.iterdir()):
    remote=next((a for a in before["assets"] if a["name"]==file.name),None)
    if remote is None:
        if not before["isDraft"]: raise ValueError("Published release missing asset "+file.name)
        gh("release","upload",tag,file)
after=state()
remote={a["name"]:a for a in after["assets"]}
if set(remote)!={p.name for p in assets.iterdir()}: raise ValueError("Asset inventory mismatch")
for p in assets.iterdir():
    a=remote[p.name]
    if a["state"]!="uploaded" or a["size"]!=p.stat().st_size or a["digest"]!="sha256:"+hashlib.sha256(p.read_bytes()).hexdigest():
        raise ValueError("Asset mismatch: "+p.name)
if after["isDraft"]:
    gh("release","edit",tag,"--draft=false","--latest")
print("Verified GitHub release:",tag,commit)
