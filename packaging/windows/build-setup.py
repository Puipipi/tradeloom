"""Create the Windows installers with an NSIS 3 Unicode compiler. No downloads."""
from pathlib import Path, PurePosixPath
import argparse, subprocess, zipfile, tempfile, hashlib
here=Path(__file__).resolve().parent
editions={
    'Personal':('员工端','TradeLoom 企业服务器客户端.exe','连接企业服务器，使用管理员开通的账号协作。','请向管理员索取公司连接和登录账号。',4,'869f6dba9024016e9fad2751a950b87ad0c5870b2a473d09f0a65d672e4d0fe3'),
    'LocalOwner':('单机合并版','Start-LocalOwner.vbs','在一台电脑上运行工作台和本地服务。无需另外安装服务器或员工端。','首次启动时请完成本机初始化。',8,'d83e83a2e87121e0436c9e64b6f3735b2bfccb3efd7f546f7072294020ab3a8f'),
    'Server':('企业服务器','Start-ServerGui.vbs','在这台电脑上部署供团队访问的企业服务。员工电脑请安装员工端。','请先完成企业初始化、邮件与访问地址配置，再分发公司连接。',8,'4bad76ec825ebf1d0460ee85f3d52f5f4891653df2c5da4db1ce12287d8b7cb5')}
def build(edition, folder, compiler):
    title,launcher,description,step,space,expected=editions[edition]
    stem='TradeLoom-'+edition+'-Windows-x64-v1.0.0'
    archive=folder/(stem+'.zip')
    with archive.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest()!=expected: raise ValueError('Expected the verified v1.0.0 portable package')
    producticon=('' if edition=='Personal' else 'server-workbench\\')+'resources\\app\\enterprise-dsh\\workbench.ico'
    icon=here.parents[1]/'apps/tradeloom-launcher/branding'/('server.ico' if edition=='Server' else 'workbench.ico')
    exe=folder/(stem+'-Setup.exe')
    with zipfile.ZipFile(archive) as source,tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        cleanup=Path(tmp)/'remove.nsh'
        files=[];dirs=set()
        for i in source.infolist():
            if i.is_dir():continue
            path=PurePosixPath(i.filename)
            if path.parts[0]!=edition or '..' in path.parts or set('"\\:*?<>|\r\n').intersection(i.filename):raise ValueError(i.filename)
            rel=path.relative_to(edition)
            files.append(rel)
            dirs.update(rel.parents)
        def literal(p):return str(p).replace('/','\\').replace('$','$$')
        with cleanup.open('w',encoding='utf-8-sig') as f:
            for path in files:
                print(r'Delete "\\?\$INSTDIR\%s"'%literal(path),file=f)
            print('IfErrors keep_program',file=f)
            for path in sorted(dirs,key=lambda p:-len(p.parts)):
                if path.parts:print(r'RMDir "\\?\$INSTDIR\%s"'%literal(path),file=f)
            print('ClearErrors\nkeep_program:',file=f)
        cfg=dict(ROLE=edition,CAPTION=title,LAUNCHER=launcher,PRODUCTICON=producticon,DESCRIPTION=description,TL_NEXT_STEP=step,
                 SPACE=space,KBYTES=sum(e.file_size for e in source.infolist())//1024,ICONFILE=icon,OUTPUT=exe,ZIPFILE=archive,LISTFILE=cleanup)
        subprocess.run([str(compiler),'/V2',*['/D'+k+'='+str(v) for k,v in cfg.items()],str(here/'setup.nsi')],check=True)
    print(exe.name,exe.stat().st_size)
if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('role',choices=editions)
    p.add_argument('directory',type=Path)
    p.add_argument('makensis',type=Path)
    args=p.parse_args()
    build(args.role,args.directory.resolve(),args.makensis.resolve())
