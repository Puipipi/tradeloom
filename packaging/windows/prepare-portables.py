"""Derive v1 installers from the audited desktop inputs, leaving all DSH bytes intact."""
import argparse, collections, hashlib, json, os, sys
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZIP_DEFLATED
base = {'LocalOwner':'1f50886a0400c19c9c8e3ea1e7a1a3f5521fda2edfaf2bd1081b18da041be187',
        'Server':'b1e5b9ff75b1adf12696d0267930b54b0cab4a97fe8b6039e0da4ccd97e5d33f',
        'Personal':'b46ce86db339b1fff7d2e026c7175ca14a5b0d3b920b43389defdb2c45a5718f'}
def need(ok,msg):
    if not ok: raise ValueError(msg)
def digest(f):
    with f.open('rb') as fp: return hashlib.file_digest(fp,'sha256').hexdigest()
def build(root,out,role):
    z=root/f'TradeLoom-{role}-Windows-x64-v6.18.0-rc.61.zip'
    need(digest(z)==base[role],'Unrecognized build input')
    out.mkdir(parents=True,exist_ok=True)
    dest=out/f'TradeLoom-{role}-Windows-x64-v1.0.0.zip'
    work=dest.with_suffix('.partial')
    replace={'resources/app/package.json'} if role=='Personal' else {
        'server-workbench/resources/app/package.json','server-workbench/resources/app/main.cjs',
        'enterprise_portal/desktop-assets-v14.json','scripts/ServerGuiBackend.ps1'}
    header=('' if role=='Personal' else 'server-workbench/')+'resources/app/index.html'
    def update(rel,data):
        if rel==header:
            need(data.count(b'<h1')==1,rel)
            return data.replace(b'<h1','<h1 title="织贸工作台 v1.0.0 · 开发者 Puipipi"'.encode())
        if rel not in replace: return data
        need(b'6.18.0-rc.61' in data,rel)
        data=data.replace(b'6.18.0-rc.61',b'1.0.0')
        if rel.endswith('/package.json'):
            data=data.replace(b'"version": "1.0.0",',b'"version": "1.0.0", '+b'"author": "Puipipi",')
            need(json.loads(data)['author']=='Puipipi','missing credit')
        return data
    seen=set()
    changes={}
    with ZipFile(z) as a, ZipFile(work,'x',ZIP_DEFLATED,compresslevel=4) as b:
        for entry in a.infolist():
            name=entry.filename
            need(name.startswith(role+'/') and '..' not in PurePosixPath(name).parts and not set('\\:*?<>|"').intersection(name) and name.casefold() not in seen and (entry.external_attr>>28)!=10,name)
            seen.add(name.casefold())
            data=a.read(entry)
            rel=name.split('/',1)[1]
            if rel in replace or rel==header:
                data=update(rel,data)
                changes[rel]=hashlib.sha256(data).hexdigest()
            b.writestr(entry,data,compress_type=ZIP_DEFLATED,compresslevel=4)
    need(set(changes)==replace|{header},'Missing version inputs')
    with ZipFile(z) as a, ZipFile(work) as b:
        need(a.namelist()==b.namelist(),'Members differ')
        for e in a.infolist():
            name=e.filename
            expected=a.read(e)
            expected=update(name.split('/',1)[1],expected)
            need(expected==b.read(name),name)
    work.rename(dest)
    print(json.dumps(dict(edition=role,files=len(seen),changed=sorted(changes),sha256=digest(dest))))
if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('input',type=Path)
    ap.add_argument('output',type=Path)
    ap.add_argument('edition',choices=base)
    a=ap.parse_args()
    build(a.input,a.output,a.edition)
