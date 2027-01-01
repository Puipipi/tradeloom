package com.tradeloom.enterprise;

import android.annotation.SuppressLint;
import android.content.Context;
import android.graphics.Bitmap;
import android.net.http.SslError;
import android.os.Message;
import android.webkit.*;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.Collections;

/** A single persistent view for one approved enterprise. No JavascriptInterface or file bridge. */
final class EnterpriseView extends WebView {
    interface Events {
        void progress(EnterpriseView v, int progress);
        void warn(EnterpriseView v, String message);
        void error(EnterpriseView v, String title, String message);
        void gone(EnterpriseView v);
        void confirm(boolean formSignal,Runnable accept);
    }
    private final Portal portal;
    private final Events events;
    private final String guard;
    private boolean busy, dead, failed, guarding, tlsFailed;
    private int generation, leaveRequest;
    private boolean guardReady, installFailed, possibleEarlyEdit, enterpriseLoading;
    private long firstEarlyTap=-1;
    private static final int CHECK_MS=1200;
    private String recovery;
    private String title = "企业工作区";
    String title() { return title; }
    boolean failed() { return failed; }
    boolean active() { return busy; }

    @SuppressLint("SetJavaScriptEnabled")
    EnterpriseView(Context context, Portal portal, Events events) {
        super(context);
        this.portal=portal;
        this.events=events;
        recovery=portal.entry(Portal.HOME);
        guard=readGuard(context);
        setSaveEnabled(false);
        setImportantForAutofill(IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        WebSettings s=getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(false);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setAllowFileAccessFromFileURLs(false);
        s.setAllowUniversalAccessFromFileURLs(false);
        s.setGeolocationEnabled(false);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setSupportMultipleWindows(true);
        s.setBuiltInZoomControls(true);
        s.setDisplayZoomControls(false);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager cookies=CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(this,false);
        setWebViewClient(new Client());
        setWebChromeClient(new Chrome());
        setDownloadListener((url,agent,disposition,mt,size) ->
                events.warn(this,"此版本不下载文件，请在企业电脑端查看。"));
    }

    private static String readGuard(Context c) {
        try (InputStream in=c.getResources().openRawResource(R.raw.guard);
             ByteArrayOutputStream out=new ByteArrayOutputStream()) {
            byte[] block=new byte[2048];
            for(int n;(n=in.read(block))!=-1;) out.write(block,0,n);
            return new String(out.toByteArray(),StandardCharsets.UTF_8);
        } catch(Exception e) { throw new IllegalStateException("Missing local form guard",e); }
    }

    void open(String route) { getPage(portal.entry(route)); }
    void refreshGet() {
        if (busy) { events.warn(this,"页面还在加载。可返回或稍后再试。"); return; }
        // Never repeat a body. A fresh, same-origin GET may require selecting the order again.
        String u=getUrl();
        getPage(!failed && portal.allows(u) ? u : recovery);
    }
    private void getPage(String url) {
        if(dead || !portal.allows(url)) return;
        beginDocument(url);
        recovery=url;
        failed=tlsFailed=false;
        busy=true;
        events.progress(this,2);
        loadUrl(url);
    }
    private void beginDocument(String url) {
        generation++;
        leaveRequest++;
        guarding=guardReady=installFailed=possibleEarlyEdit=false;
        enterpriseLoading=portal.isEnterprise(url);
        firstEarlyTap=-1;
    }
    private void installGuard(String url) {
        int g=generation;
        evaluateJavascript(guard+"\n;typeof window.__tlGuard==='function' && "+
                "!(document.activeElement && document.activeElement.matches('input,textarea,select,[contenteditable=true]'))",result->{
            if(dead || failed || generation!=g || !url.equals(getUrl()))return;
            guardReady="true".equals(result);
            installFailed=!guardReady;
            enterpriseLoading=false;
            // Readiness never triggers a deferred navigation.
        });
    }
    private void noteInteraction() {
        // The JS listener cannot reconstruct edits made before its installation.
        if(!guardReady)possibleEarlyEdit=true;
        // Invalidate a clean response if input arrived while the check was running.
        if(guarding) { guarding=false; leaveRequest++; }
    }
    @Override public boolean dispatchTouchEvent(android.view.MotionEvent event) {
        if(event.getActionMasked()==android.view.MotionEvent.ACTION_DOWN)noteInteraction();
        return super.dispatchTouchEvent(event);
    }
    @Override public boolean dispatchKeyEvent(android.view.KeyEvent event) {
        if(event.getAction()==android.view.KeyEvent.ACTION_DOWN)noteInteraction();
        return super.dispatchKeyEvent(event);
    }
    void guardLeave(Runnable next) {
        if(dead || guarding)return;
        String url=getUrl();
        if(failed || (!enterpriseLoading && !portal.isEnterprise(url))) { next.run(); return; }
        if(!guardReady && !installFailed) {
            long now=android.os.SystemClock.elapsedRealtime();
            if(firstEarlyTap<0)firstEarlyTap=now;
            if(now-firstEarlyTap<CHECK_MS) {
                events.warn(this,"正在检查页面，请稍后再点一次。");
                return;
            }
        }
        int request=++leaveRequest;
        Runnable proceed=()->{
            if(dead || failed || request!=leaveRequest || url==null || !url.equals(getUrl()))return;
            leaveRequest++;
            next.run();
        };
        if(!guardReady) { events.confirm(false,proceed); return; }
        guarding=true;
        Runnable fallback=()->{
            if(dead || failed || !guarding || request!=leaveRequest)return;
            guarding=false;
            events.confirm(false,proceed);
        };
        postDelayed(fallback,CHECK_MS);
        evaluateJavascript("try{typeof window.__tlGuard==='function'?window.__tlGuard():null}catch(e){null}",clean->{
            if(dead || failed || !guarding || request!=leaveRequest)return;
            removeCallbacks(fallback);
            guarding=false;
            if("true".equals(clean) && !possibleEarlyEdit)proceed.run();
            else events.confirm("false".equals(clean),proceed);
        });
    }
    void dispose(boolean forget) {
        dead=true;
        guarding=false;
        if (forget) { clearCache(true); clearHistory(); clearFormData(); clearSslPreferences(); }
        stopLoading();
        setWebChromeClient(null);
        setWebViewClient(new WebViewClient());
        destroy();
    }
    private void fail(String a,String b) {
        if(dead)return;
        guarding=false; leaveRequest++;
        busy=false; failed=true;
        events.error(this,a,b);
    }
    private class Client extends WebViewClient {
        @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
            if(dead)return true;
            if(!portal.allows(r.getUrl().toString())) {
                if(r.isForMainFrame())events.warn(EnterpriseView.this,"已拦截企业地址以外的链接。");
                return true;
            }
            return false;
        }
        @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
            if (portal.allows(r.getUrl().toString())) return null;
            return new WebResourceResponse("text/plain","utf-8",403,"Blocked",
                    Collections.singletonMap("Cache-Control","no-store"),new ByteArrayInputStream(new byte[0]));
        }
        @Override public void onPageStarted(WebView v,String url,Bitmap icon) {
            if(dead)return;
            if(!portal.allows(url)) {
                stopLoading();
                fail("已停止跳转","目标不属于当前企业地址。请返回业务首页。");
                return;
            }
            beginDocument(url);
            busy=true; failed=tlsFailed=false;
            if(url.startsWith(portal.origin+"/accounts/login/")) title="企业登录";
            else if(url.startsWith(portal.entry(Portal.MEMBERS))) title="工厂填报";
            else if(url.startsWith(portal.origin+"/enterprise/workbench/panes/trade-operations/")) title="订单工作台";
            else if(url.equals(portal.entry(Portal.HOME))) title="业务首页";
            else title="企业工作区";
            events.progress(EnterpriseView.this,4);
        }
        @Override public void onPageFinished(WebView v,String url) {
            if(dead || failed || !portal.allows(url) || !url.equals(getUrl())) return;
            busy=false;
            recovery=url;
            installGuard(url);
            events.progress(EnterpriseView.this,100);
        }
        @Override public void onReceivedSslError(WebView v,SslErrorHandler h,SslError error) {
            h.cancel();
            if (!dead && (error==null || error.getUrl()==null || error.getUrl().equals(getUrl()))) {
                tlsFailed=true;
                fail("证书验证失败","请核对企业地址、设备时间和服务器证书。无法略过验证。");
            }
        }
        @Override public void onReceivedError(WebView v,WebResourceRequest r,WebResourceError error) {
            if (dead || !r.isForMainFrame() || tlsFailed) return;
            if(portal.allows(r.getUrl().toString())) recovery=r.getUrl().toString();
            if (error.getErrorCode()==ERROR_FAILED_SSL_HANDSHAKE)
                fail("安全连接失败","请检查证书和设备时间，或联系企业管理员。");
            else fail("暂时无法打开页面","请检查网络或企业专网。若刚提交过日报，请先核对保存结果，避免重复填报。");
        }
        @Override public void onReceivedHttpError(WebView v,WebResourceRequest r,WebResourceResponse response) {
            if(dead || !r.isForMainFrame()) return;
            int status=response.getStatusCode();
            if(status>=500) {
                if(portal.allows(r.getUrl().toString())) recovery=r.getUrl().toString();
                fail("企业服务暂不可用","服务返回 "+status+"。已提交的内容请先核对结果，重试只会重新读取页面。");
            } else if(status>=400) {
                events.warn(EnterpriseView.this,status==403 ?
                    "暂无权限或登录已过期，请核对账号和任务分配。":"请查看服务器提示，状态码 "+status+"。");
            }
        }
        @Override public void onFormResubmission(WebView v, Message dont, Message resend) {
            dont.sendToTarget();
            if(!dead) {
                busy=false;
                events.progress(EnterpriseView.this,100);
                events.warn(EnterpriseView.this,"已阻止重复提交，请从业务首页核对结果。");
            }
        }
        @Override public boolean onRenderProcessGone(WebView v,RenderProcessGoneDetail detail) {
            dead=true;
            events.gone(EnterpriseView.this);
            return true;
        }
    }
    private class Chrome extends WebChromeClient {
        @Override public void onProgressChanged(WebView v,int n) {
            if (!dead && !failed && busy) events.progress(EnterpriseView.this,Math.min(n,96));
        }
        @Override public void onPermissionRequest(PermissionRequest req) { req.deny(); }
        @Override public void onGeolocationPermissionsShowPrompt(String origin,GeolocationPermissions.Callback c) {
            c.invoke(origin,false,false);
        }
        @Override public boolean onCreateWindow(WebView view,boolean dialog,boolean gesture,Message result) {
            events.warn(EnterpriseView.this,"此版本不打开弹出窗口。");
            return false;
        }
        @Override public boolean onShowFileChooser(WebView v,ValueCallback<android.net.Uri[]> result,FileChooserParams params) {
            result.onReceiveValue(null);
            events.warn(EnterpriseView.this,"此版本不读取手机文件，请在企业电脑端上传。");
            return true;
        }
    }
}
