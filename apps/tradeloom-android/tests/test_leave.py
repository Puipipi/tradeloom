"""Exercise the shipped Android leave methods with an offline, deterministic callback queue."""
from pathlib import Path
import os, shutil, subprocess, tempfile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT/"src/com/tradeloom/enterprise"
VIEW = (SRC/"EnterpriseView.java").read_text(encoding="utf8")
TEST = r'''package com.tradeloom.enterprise;
import java.util.function.Consumer;

final class LeaveTest {
    private final Portal portal=Portal.parse("https://portal.example");
    private final LeaveTest events=this;
    private final String guard="fixture";
    private String url=portal.entry(Portal.HOME);
    private long clock;
    private int moves, checks, notices, unknown, forms;
    private Runnable timer, approval;
    private Consumer<String> install, reply;

    // FIELDS
    private String getUrl(){ return url; }
    private void postDelayed(Runnable callback,int ms){
        if(ms!=1200)throw new AssertionError("timeout");
        timer=callback;
    }
    private void removeCallbacks(Runnable callback){
        if(callback!=timer)throw new AssertionError("timer");
        timer=null;
    }
    private void evaluateJavascript(String code,Consumer<String> callback){
        if(code.startsWith(guard))install=callback;
        else { checks++; reply=callback; }
    }
    private void confirm(boolean formSignal,Runnable next) {
        if(formSignal)forms++;else unknown++;
        approval=next;
    }
    private void warn(LeaveTest view,String text){
        if(!text.contains("正在检查"))throw new AssertionError("notice");
        notices++;
    }
    // METHODS

    private static int cases;
    LeaveTest(){beginDocument(url);}
    private static LeaveTest ready(){
        LeaveTest v=new LeaveTest();
        v.installGuard(v.url); v.install.accept("true");
        return v;
    }
    private void tap(){guardLeave(()->moves++);}
    private void expect(String test,int n,int m,int u,int f,int c) {
        if(notices!=n || moves!=m || unknown!=u || forms!=f || checks!=c)throw new AssertionError(test);
        cases++;
    }
    public static void main(String[] args) {
        LeaveTest v=new LeaveTest();
        v.tap(); v.expect("early",1,0,0,0,0);
        v.installGuard(v.url); v.tap(); v.expect("ack pending",2,0,0,0,0);
        v.install.accept("true"); v.expect("no deferred jump",2,0,0,0,0);
        v.tap(); v.reply.accept("true"); v.expect("fresh clean tap",2,1,0,0,1);
        v=ready(); v.tap(); v.reply.accept("false"); v.expect("dirty",0,0,0,1,1);
        v.approval=null; v.tap(); v.reply.accept("false"); v.expect("cancel preserves dirty",0,0,0,2,2);
        v.approval.run(); v.approval.run(); v.expect("explicit approval once",0,1,0,2,2);
        for(String state:new String[]{"null","false",null}) {
            v=new LeaveTest(); v.installGuard(v.url); v.install.accept(state); v.tap();
            v.expect("install unknown",0,0,1,0,0);
        }
        v=new LeaveTest(); v.tap(); v.clock=1199; v.tap(); v.expect("not expired",2,0,0,0,0);
        v.clock=1200; v.tap(); v.expect("install missing",2,0,1,0,0);
        v=ready(); v.tap(); v.tap(); v.expect("tap while pending",0,0,0,0,1);
        v.timer.run(); Consumer<String> late=v.reply;
        late.accept("true"); v.expect("timeout and late clean",0,0,1,0,1);
        v.tap(); late.accept("true"); v.expect("old response during next check",0,0,1,0,2);
        v.reply.accept("false");v.expect("fresh result retained",0,0,1,1,2);
        v=ready(); v.tap(); v.noteInteraction(); v.reply.accept("true"); v.expect("interaction during check",0,0,0,0,1);
        v=new LeaveTest(); v.noteInteraction(); v.installGuard(v.url);v.install.accept("true");
        v.tap(); v.reply.accept("true");v.expect("possible edit before guard",0,0,1,0,1);
        v=ready(); v.tap(); v.reply.accept("null"); v.expect("probe exception",0,0,1,0,1);
        v.beginDocument(v.url); v.approval.run();v.expect("stale confirmation",0,0,1,0,1);
        v=ready(); v.tap(); v.beginDocument(v.url); v.reply.accept("true");v.timer.run();
        v.expect("navigation invalidates response",0,0,0,0,1);
        v=new LeaveTest(); v.installGuard(v.url);v.beginDocument(v.url);v.install.accept("true");v.tap();
        v.expect("stale installation",1,0,0,0,0);
        v=ready(); v.tap();v.dead=true; v.reply.accept("true"); v.timer.run();v.expect("disposed",0,0,0,0,1);
        System.out.println("PASS "+cases+" synthetic native leave checks");
    }
}
'''

def javascript(env):
    """Check the exact expressions passed to evaluateJavascript with a synthetic page."""
    import json, re
    suffix=VIEW.split("evaluateJavascript(guard+",1)[1].split(",result->",1)[0]
    suffix="".join(json.loads(s) for s in re.findall(r'"(?:\\.|[^"\\])*"',suffix))
    probe=VIEW.split('evaluateJavascript("',1)[1].split('",clean->',1)[0]
    payload={"script":(ROOT/"res/raw/guard.js").read_text(encoding="utf8")+suffix,"probe":probe}
    test=r"""
    const vm = require('node:vm'), assert = require('node:assert/strict');
    const {script,probe} = JSON.parse(require('node:fs').readFileSync(0,'utf8'));
    function page(focused=false, warning=false) {
      const window={};window.top=window;
      const listeners={};
      const document={head:{appendChild(){}}, createElement(){return {};},
        activeElement:{matches(){return focused;}},
        querySelector(){return warning?{}:null;},
        addEventListener(name,fn){listeners[name]=fn;}};
      const ctx=vm.createContext({document,window,location:{pathname:'/enterprise/'}});
      return {
        install:()=>vm.runInContext(script,ctx),
        probe:()=>vm.runInContext(probe,ctx),
        fail:()=>{window.__tlGuard=()=>{throw Error('unavailable');};},
        edit:()=>listeners.input({target:{
          get value(){throw Error('must not read field values');},
          matches:s=>s==='textarea,select,input',form:{method:'post'}}})
      };
    }
    const home=page();
    assert.equal(home.probe(),null);
    assert.equal(home.install(),true);
    assert.equal(home.probe(),true);
    home.edit();
    assert.equal(home.probe(),false);
    assert.equal(home.install(),true);
    assert.equal(home.probe(),false);
    assert.equal(page(true).install(),false);
    const preview=page(false,true);
    assert.equal(preview.install(),true);
    assert.equal(preview.probe(),false);
    const errored=page();errored.fail();
    assert.equal(errored.probe(),null);
    console.log('PASS 10 synthetic WebView expression checks');
    """
    subprocess.run(["node","-e",test],input=json.dumps(payload).encode("utf8"),env=env,check=True)


def main():
    fields=VIEW[VIEW.index("    private boolean busy,"):VIEW.index("    private String recovery;")]
    # Keep the actual state transitions. Replace only the Android clock with a test clock.
    methods=VIEW[VIEW.index("    private void beginDocument("):VIEW.index("    @Override public boolean dispatchTouchEvent")]
    methods+=VIEW[VIEW.index("    void guardLeave("):VIEW.index("    void dispose(")]
    source=TEST.replace("// FIELDS",fields).replace("// METHODS",methods.replace("android.os.SystemClock.elapsedRealtime()", "clock"))
    home=os.environ.get("JAVA_HOME")
    compiler=shutil.which("javac")
    if not home and not compiler:
        raise SystemExit("Set JAVA_HOME or supply a JDK on PATH")
    jdk=Path(home)/"bin" if home else Path(compiler).resolve().parent
    ext=".exe" if os.name=="nt" else ""
    scratch=ROOT/"tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        probe=Path(work)/"LeaveTest.java"
        probe.write_text(source,encoding="utf8")
        vm=["-XX:-UsePerfData","-Duser.home="+work,"-Djava.io.tmpdir="+work]
        env={k:v for k,v in os.environ.items() if k.upper() in ("PATH","SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","SYSTEMDRIVE")}
        env.update(TMP=work,TEMP=work,TMPDIR=work,HOME=work,USERPROFILE=work)
        javascript(env)
        subprocess.run([jdk/("javac"+ext),*["-J"+v for v in vm],"-encoding","UTF-8","--release","8","-Xlint:-options",
                        "-d",work,SRC/"Portal.java",probe],env=env,check=True)
        subprocess.run([jdk/("java"+ext),*vm,"-cp",work,"com.tradeloom.enterprise.LeaveTest"],env=env,check=True)

if __name__=="__main__":
    main()
