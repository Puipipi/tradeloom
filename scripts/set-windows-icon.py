"""Set the icon on the packaged Windows shell, before signing. Never edit the source runtime."""
import ctypes as c
import struct
from pathlib import Path
import sys
from ctypes import wintypes as w
dll=c.WinDLL('kernel32',use_last_error=True)
def api(name,result,*args):
    fn=getattr(dll,name)
    fn.argtypes=args
    fn.restype=result
    return fn
H=w.HANDLE
P=c.c_void_p
W=w.LPCWSTR
cb=c.WINFUNCTYPE(w.BOOL,H,P,P,P)
load=api('LoadLibraryExW',H,W,H,w.DWORD)
free=api('FreeLibrary',w.BOOL,H)
enum=api('EnumResourceNamesW',w.BOOL,H,P,cb,P)
def ids(h,kind):
    out=[]
    def add(_,t,n,p):
        if n>65535:return False
        out.append(n)
        return True
    if not enum(h,kind,cb(add),None): raise c.WinError(c.get_last_error())
    return out
exe=sys.argv[1]
h=load(exe,None,2)
if not h:raise c.WinError(c.get_last_error())
try:
    groups=ids(h,14)
    icons=ids(h,3)
    lang_cb=c.WINFUNCTYPE(w.BOOL,H,P,P,w.WORD,P)
    languages=[]
    def add_lang(_,t,n,lang,p):
        languages.append(lang)
        return True
    enum_lang=api('EnumResourceLanguagesW',w.BOOL,H,P,P,lang_cb,P)
    if not enum_lang(h,14,1,lang_cb(add_lang),None): raise c.WinError(c.get_last_error())
finally:
    free(h)

if groups != [1] or len(languages)!=1 or Path(exe).name.lower()=='electron.exe':
    raise ValueError("Expected a renamed, single-icon Electron shell")
data=Path(sys.argv[2]).read_bytes()
reserved, kind, count=struct.unpack_from('<HHH',data)
if (reserved,kind)!=(0,1) or count < max(icons):
    raise ValueError('Invalid or incomplete application icon')
begin=api('BeginUpdateResourceW',H,W,w.BOOL)
update=api('UpdateResourceW',w.BOOL,H,P,P,w.WORD,P,w.DWORD)
end=api('EndUpdateResourceW',w.BOOL,H,w.BOOL)
handle=begin(exe,False)
if not handle:raise c.WinError(c.get_last_error())
def write_resource(kind,index,blob):
    if not update(handle,kind,index,languages[0],blob,len(blob)):
        raise c.WinError(c.get_last_error())
try:
    group=data[:6]
    for i in range(count):
        pos=6+16*i
        size,offset=struct.unpack_from('<II',data,pos+8)
        blob=data[offset:offset+size]
        if not size or len(blob)!=size:
            raise ValueError('Truncated application icon')
        write_resource(3,i+1,blob)
        group+=data[pos:pos+12]+struct.pack('<H',i+1)
    write_resource(14,1,group)
except BaseException:
    end(handle,True)
    raise
if not end(handle,False):raise c.WinError(c.get_last_error())
