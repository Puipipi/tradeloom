package com.tradeloom.enterprise;

import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.graphics.Insets;
import android.os.*;
import android.text.InputType;
import android.text.TextUtils;
import android.view.*;
import android.view.inputmethod.*;
import android.webkit.*;
import android.widget.*;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.SSLException;
import static com.tradeloom.enterprise.LoomUI.*;

public final class MainActivity extends Activity implements EnterpriseView.Events {
    private LoomUI ui;
    private SharedPreferences prefs;
    private Portal site;
    private String company, companyId;
    private final ExecutorService probe=Executors.newSingleThreadExecutor();
    private volatile int checkVersion;
    private boolean checking, clearing, verified;
    private FrameLayout root, pageArea;
    private LinearLayout browser;
    private ScrollView sheet;
    private ProgressBar bar;
    private TextView header, subhead, notice;
    private LinearLayout problem;
    private EnterpriseView page;
    private Button checkButton;
    private EditText address;
    private boolean settingUp;
    private AlertDialog dialog;
    private Toast toast;
    private static final String PREFS="approved-site";

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        ui=new LoomUI(this);
        prefs=getSharedPreferences(PREFS,MODE_PRIVATE);
        site=Portal.parse(prefs.getString("origin",""));
        company=prefs.getString("name","");
        companyId=prefs.getString("id","");
        if(!Portal.validName(company) || companyId.isEmpty())site=null;
        root=new FrameLayout(this);
        root.setBackgroundColor(PAPER);
        setContentView(root);
        if(Build.VERSION.SDK_INT>=30) configureInsets();
        buildBrowser();
        if (site==null) showConfig(); else dashboard();
    }

    @android.annotation.TargetApi(30)
    private void configureInsets(){
        getWindow().setDecorFitsSystemWindows(false);
        root.setOnApplyWindowInsetsListener((v,win)->{
            Insets i=win.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout()
                    | WindowInsets.Type.ime());
            v.setPadding(i.left,i.top,i.right,i.bottom);
            return WindowInsets.CONSUMED;
        });
        // API 30 PhoneWindow may not have a DecorView on the first onCreate pass.
        // Read only from the attached content view and tolerate no controller.
        root.post(()->{
            if(isFinishing() || isDestroyed() || !root.isAttachedToWindow()) return;
            WindowInsetsController ctl=root.getWindowInsetsController();
            if(ctl!=null){
                int light=WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS |
                        WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                ctl.setSystemBarsAppearance(light,light);
            }
            root.requestApplyInsets();
        });
    }

    private void say(String msg) {
        if(toast!=null) toast.cancel();
        toast=Toast.makeText(this,msg,Toast.LENGTH_LONG);
        toast.show();
    }
    private void ask(String title,String message,String positive,Runnable action){
        if(isDestroyed() || isFinishing() || clearing)return;
        if(dialog!=null)dialog.dismiss();
        dialog=new AlertDialog.Builder(this)
            .setTitle(title).setMessage(message).setNegativeButton("取消",null)
            .setPositiveButton(positive,(d,w)->action.run()).create();
        dialog.show();
    }
    @Override public void confirm(boolean formSignal,Runnable accept) {
        String message=formSignal
                ? "页面有填写或待核对的表单。离开后可能需要重新填写。"
                : "暂时无法确认本页是否有未保存的内容。请先核对，离开后可能需要重新填写。";
        ask("离开当前页面？",message,"仍要离开",accept);
    }
    private void guarded(Runnable run){
        EnterpriseView target=page;
        if(target==null)run.run();
        else target.guardLeave(()->{if(page==target && !isDestroyed())run.run();});
    }
    private void hideKeyboard(){
        View view=getCurrentFocus();
        if(view!=null) {
            ((InputMethodManager)getSystemService(INPUT_METHOD_SERVICE)).hideSoftInputFromWindow(view.getWindowToken(),0);
            view.clearFocus();
        }
    }

    private LinearLayout makeSheet(boolean settings) {
        cancelProbe();
        hideKeyboard();
        settingUp=settings;
        if(sheet!=null)root.removeView(sheet);
        browser.setVisibility(View.GONE);
        sheet=new ScrollView(this);
        sheet.setFillViewport(true);sheet.setBackgroundColor(PAPER);
        FrameLayout wrapper=new FrameLayout(this);
        sheet.addView(wrapper,MATCH,WRAP);
        LinearLayout content=ui.col();
        ui.pad(content,18,20);
        FrameLayout.LayoutParams box=new FrameLayout.LayoutParams(MATCH,WRAP,Gravity.TOP|Gravity.CENTER_HORIZONTAL);
        wrapper.addView(content,box);
        wrapper.addOnLayoutChangeListener((v,l,t,r,b,ol,ot,or,ob)->{
            if (r<=l) return;
            int target=Math.min(ui.dp(590),r-l);
            if(content.getLayoutParams().width!=target) {
                FrameLayout.LayoutParams p=(FrameLayout.LayoutParams)content.getLayoutParams();
                p.width=target;content.setLayoutParams(p);
            }
        });
        root.addView(sheet,MATCH,MATCH);
        checkButton=null;address=null;notice=null;
        return content;
    }

    private void note(LinearLayout content){
        notice=ui.add(content,ui.text("",14,RUST,false),9);
        notice.setVisibility(View.GONE);
        notice.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
    }
    private void showConfig() {
        LinearLayout content=makeSheet(true);
        if(site!=null)ui.add(content,ui.button("‹  返回工作台",false,this::dashboard),0);
        ui.add(content,ui.new Banner("连接你的企业","使用公司提供的织贸地址，进入业务系统。"),site==null?0:12);
        LinearLayout form=ui.card(content,16);
        TextView label=ui.add(form,ui.text("企业服务器",16,INK,true),0);
        address=new EditText(this);
        address.setId(View.generateViewId());label.setLabelFor(address.getId());
        address.setSingleLine(true);
        address.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_URI|InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        address.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        address.setImeOptions(EditorInfo.IME_ACTION_GO);
        address.setSaveEnabled(false);
        address.setHint("企业域名或 HTTPS 地址");
        address.setHintTextColor(MUTE);address.setTextColor(INK);address.setTextSize(16);
        address.setBackground(ui.rounded(PAPER,12,LINE));ui.pad(address,13,14);
        if(site!=null)address.setText(site.origin);
        ui.add(form,address,10);
        ui.add(form,ui.text("只填域名和可选端口，勿粘贴登录链接、账号或验证码。",13,MUTE,false),9);
        checkButton=ui.add(form,ui.button("核对企业",true,this::checkInput),18);
        address.setOnEditorActionListener((v,action,key)->{
            if(action==EditorInfo.IME_ACTION_GO){checkInput();return true;}return false;
        });
        note(form);
        ui.add(content,ui.text("首次连接",16,INK,true),21);
        ui.add(content,ui.text("先核对企业名称和地址，再在企业登录页输入账号。请按页面提示完成邮箱验证。",14,MUTE,false),6);
        companions(content);
        if(site!=null) {
            Button clear=ui.add(content,ui.button("移除这台手机上的企业连接",false,()->ask(
                "移除本机连接？","将关闭当前页面、清除本机网页会话和企业地址。未提交的填写内容会丢失。此操作不会注销其他设备。","移除连接",
                ()->clearSite(()->{site=null;company=companyId="";verified=false;showConfig();}))),20);
            clear.setTextColor(RUST);
        }
    }

    private void dashboard() {
        if(site==null){showConfig();return;}
        LinearLayout content=makeSheet(false);
        ui.add(content,ui.new Banner(company,site.hostPort),0);
        if(page!=null)ui.add(content,ui.button("继续查看  ·  "+page.title(),true,this::showBrowser),12);
        note(content);
        ui.add(content,ui.text("企业工作台",19,INK,true),20);
        ui.action(content,"首","业务首页","客户、订单与我的待办",()->enter(Portal.HOME));
        ui.action(content,"报","工厂填报","从分配给我的订单进入生产日报",()->enter(Portal.MEMBERS));
        ui.action(content,"单","订单工作台","负责人按订单查看生产和进度",()->enter(Portal.OWNER));
        companions(content);
        ui.add(content,ui.text("连接管理",16,INK,true),19);
        ui.action(content,"登","企业登录","在企业页面完成账号和邮箱验证",()->enter(Portal.LOGIN));
        ui.action(content,"设","服务器设置","核对地址、切换企业或移除本机连接",this::showConfig);
        ui.add(content,ui.text("业务范围由企业账号和订单分工决定。请在企业页面内退出登录。",13,MUTE,false),14);
        ui.add(content,ui.text("织贸工作台 v1.0.0  ·  开发者 Puipipi",13,MUTE,false),10);
    }

    private void companions(LinearLayout content) {
        ui.add(content,ui.text("打开其他应用",16,INK,true),20);
        LinearLayout row=ui.add(content,ui.row(),10);
        ui.flex(row,ui.button("DSH Go",false,()->launch(Portal.GO,"DSH Go")));
        row.addView(new Space(this),ui.dp(10),1);
        ui.flex(row,ui.button("DSH Orb",false,()->launch(Portal.ORB,"DSH Orb")));
        ui.add(content,ui.text("仅切换到已安装的独立应用，不传递账号、页面或单据。",13,MUTE,false),8);
    }
    private void launch(String id,String label) {
        if(!Portal.GO.equals(id) && !Portal.ORB.equals(id))return;
        try {
            PackageManager pm=getPackageManager();
            Intent launch=pm.getLaunchIntentForPackage(id);
            ComponentName target=launch==null?null:launch.getComponent();
            if(target==null || !id.equals(target.getPackageName())) {
                say("未找到 "+label+" 正式版，请确认已安装并启用。");return;
            }
            Intent explicit=new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
                .setComponent(target).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(explicit);
        } catch(ActivityNotFoundException|SecurityException failure) {
            say("无法打开 "+label+"，请检查应用是否可用。");
        }
    }
    private void notice(String msg) {
        if (notice==null || sheet==null){say(msg);return;}
        notice.setText(msg);notice.setVisibility(View.VISIBLE);
        if(!settingUp)sheet.smoothScrollTo(0,0);
    }
    private void checkInput() {
        if(address==null || checking || clearing)return;
        hideKeyboard();
        Portal selected=Portal.parse(address.getText().toString());
        if(selected==null) {
            notice("地址无效。请只填写企业域名或 HTTPS 地址和端口，不含路径、参数或账号。");return;
        }
        verify(selected,null);
    }

    private void cancelProbe(){
        checkVersion++;
        checking=false;
    }
    private void verify(Portal selected,String route) {
        if(checking || clearing)return;
        int check=++checkVersion;
        checking=true;
        if(address!=null)address.setEnabled(false);
        if(checkButton!=null){checkButton.setEnabled(false);checkButton.setText("正在核对…");}
        notice.setTextColor(TEAL);notice("正在通过 HTTPS 读取企业名称…");
        probe.execute(()->{
            if(check!=checkVersion)return; // Skip superseded checks still waiting in the queue.
            Identity response=null;
            String error=null;
            try { response=Identity.check(selected); }
            catch (Identity.Unavailable e) { error=e.getMessage(); }
            catch (SSLException e) { error="证书或加密连接验证失败。请核对企业地址和设备时间。"; }
            catch (Identity.Invalid|org.json.JSONException e) { error="未读到有效的织贸企业标识。请核对地址，或联系管理员确认服务版本。"; }
            catch (Exception e) { error="暂时无法连接。请检查地址、网络或企业专网后重试。"; }
            final Identity info=response;
            final String message=error;
            runOnUiThread(()->{
                if (isDestroyed() || isFinishing() || check!=checkVersion)return;
                checking=false;
                if(address!=null)address.setEnabled(true);
                if(checkButton!=null){checkButton.setEnabled(true);checkButton.setText("核对企业");}
                notice.setVisibility(View.GONE);notice.setTextColor(RUST);
                if(message!=null){notice(message);return;}
                boolean same=site!=null && site.origin.equals(selected.origin) && info.id.equals(companyId);
                if(route!=null) {
                    if(!same) {
                        notice("该地址的企业标识已变更。请先向管理员核实，再从服务器设置重新连接。");return;
                    }
                    verified=true;
                    company=info.name;
                    prefs.edit().putString("name",company).apply();
                    open(route);return;
                }
                boolean replacing=site!=null && !same;
                String prompt=info.name+"\n"+selected.origin+
                    "\n\n请与公司提供的信息核对一致后继续。"+
                    (replacing?"\n将关闭原企业页面并清除本机登录状态，未保存的内容会丢失。":"");
                ask(replacing?"切换企业？":"确认企业信息",prompt,same?"返回工作台":"进入登录页",()->{
                    if(same){verified=true;company=info.name;prefs.edit().putString("name",company).apply();dashboard();}
                    else clearSite(()->{
                        site=selected;company=info.name;companyId=info.id;verified=true;
                        prefs.edit().putString("origin",site.origin).putString("id",companyId).putString("name",company).apply();
                        open(Portal.LOGIN);
                    });
                });
            });
        });
    }
    private void clearSite(Runnable next) {
        cancelProbe();clearing=true;verified=false;
        hideKeyboard();
        root.setEnabled(false);
        if(sheet!=null)sheet.setVisibility(View.GONE);
        ProgressBar wait=new ProgressBar(this);
        root.addView(wait,new FrameLayout.LayoutParams(WRAP,WRAP,Gravity.CENTER));
        try {
            if(page!=null) {
                pageArea.removeView(page);
                page.dispose(true);
                page=null;
            }
            prefs.edit().clear().apply();
            WebStorage.getInstance().deleteAllData();
            CookieManager cookies=CookieManager.getInstance();
            cookies.removeAllCookies(ignored->{
                if(isDestroyed() || isFinishing())return;
                cookies.flush();
                root.removeView(wait);
                root.setEnabled(true);clearing=false;
                next.run();
            });
        }catch(RuntimeException broken){
            root.removeView(wait);root.setEnabled(true);clearing=false;
            site=null;showConfig();
            notice("无法清除网页会话。请检查系统 WebView 或在系统设置中清除本应用的数据。");
        }
    }
    private void enter(String route) {
        if(clearing || checking)return;
        if(site==null){showConfig();return;}
        if(!verified){verify(site,route);return;}
        guarded(()->open(route));
    }
    private void open(String route) {
        if(site==null || !verified || clearing)return;
        if(page==null) {
            try {
                page=new EnterpriseView(this,site,this);
                pageArea.addView(page,0,new FrameLayout.LayoutParams(MATCH,MATCH));
            } catch(RuntimeException missing) {
                dashboard();notice("无法打开网页组件。请检查 Android 系统 WebView 是否可用。");return;
            }
        }
        showBrowser();
        page.open(route);
    }
    private void showBrowser() {
        if(page==null || site==null)return;
        hideKeyboard();
        cancelProbe();
        if(sheet!=null){root.removeView(sheet);sheet=null;address=null;notice=null;checkButton=null;}
        browser.setVisibility(View.VISIBLE);
        header.setText(page.title());
        subhead.setText(site.hostPort);
        if (!page.failed())page.requestFocus();
    }
    private void buildBrowser(){
        browser=ui.col();root.addView(browser,MATCH,MATCH);
        LinearLayout head=ui.add(browser,ui.row(),0);ui.pad(head,12,4);
        ImageView mark=new ImageView(this);mark.setBackground(ui.rounded(DEEP,11,0));mark.setImageResource(R.drawable.loom);
        head.addView(mark,ui.dp(37),ui.dp(37));
        LinearLayout labels=ui.flex(head,ui.col());ui.pad(labels,10,1);
        header=ui.add(labels,ui.text("企业登录",16,INK,true),0);
        subhead=ui.add(labels,ui.text("",12,MUTE,false),0);subhead.setSingleLine(true);
        subhead.setEllipsize(TextUtils.TruncateAt.MIDDLE);
        Button reload=ui.button("刷新",false,this::refresh);
        head.addView(reload,ui.dp(64),WRAP);
        bar=new ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal);
        browser.addView(bar,MATCH,ui.dp(3));bar.setMax(100);
        pageArea=new FrameLayout(this);pageArea.setBackgroundColor(WHITE);
        browser.addView(pageArea,new LinearLayout.LayoutParams(MATCH,0,1));
        LinearLayout nav=ui.add(browser,ui.row(),0);ui.pad(nav,5,5);
        ui.flex(nav,ui.button("返回",false,this::back));
        ui.flex(nav,ui.button("首页",false,()->enter(Portal.HOME)));
        ui.flex(nav,ui.button("填报",true,()->enter(Portal.MEMBERS)));
        ui.flex(nav,ui.button("更多",false,this::dashboard));
    }
    private void refresh() {
        if(page!=null)guarded(()->page.refreshGet());
        else enter(Portal.HOME);
    }
    @Override public void progress(EnterpriseView v,int progress) {
        if(v!=page)return;
        header.setText(v.title());
        bar.setVisibility(progress>=100?View.INVISIBLE:View.VISIBLE);
        bar.setProgress(progress);
        if(problem!=null){pageArea.removeView(problem);problem=null;}
        v.setVisibility(View.VISIBLE);
    }
    @Override public void warn(EnterpriseView v,String message){if(v==page)say(message);}
    @Override public void error(EnterpriseView v,String title,String message) {
        if(page!=v)return;
        if(v!=null)v.setVisibility(View.INVISIBLE);
        bar.setVisibility(View.INVISIBLE);
        if(problem!=null)pageArea.removeView(problem);
        problem=ui.col();ui.pad(problem,24,14);
        ui.add(problem,ui.text(title,21,INK,true),0);
        ui.add(problem,ui.text(message,14,MUTE,false),8);
        ui.add(problem,ui.button("重新读取",true,this::refresh),20);
        ui.add(problem,ui.button("返回工作台",false,this::dashboard),9);
        pageArea.addView(problem,new FrameLayout.LayoutParams(MATCH,WRAP,Gravity.CENTER));
    }
    @Override public void gone(EnterpriseView v) {
        if(v!=page)return;
        pageArea.removeView(v);
        page=null;
        v.destroy();
        error(null,"网页组件已停止","请重新打开业务首页，再核对刚才的操作。未提交的内容可能丢失。");
    }
    private void back(){
        if(clearing)return;
        if(sheet!=null) {
            if(settingUp && site!=null)dashboard();
            else if(page!=null)showBrowser();
            else super.onBackPressed();
            return;
        }
        if(page==null || !page.canGoBack()){dashboard();return;}
        guarded(()->{if(page!=null)page.goBack();});
    }
    @Override public void onBackPressed(){ back(); }
    @Override protected void onPause(){
        if(page!=null)page.onPause();
        super.onPause();
    }
    @Override protected void onResume(){
        super.onResume();
        if(page!=null)page.onResume();
    }
    @Override protected void onDestroy(){
        cancelProbe();probe.shutdownNow();
        if(dialog!=null)dialog.dismiss();
        if(toast!=null)toast.cancel();
        if(page!=null){pageArea.removeView(page);page.dispose(false);page=null;}
        super.onDestroy();
    }
}
