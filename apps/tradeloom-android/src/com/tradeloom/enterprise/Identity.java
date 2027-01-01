package com.tradeloom.enterprise;

import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.IOException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import javax.net.ssl.HttpsURLConnection;

/** A bounded, cookie-free JSON check before loading a new enterprise site. */
final class Identity {
    final String id, name;
    private Identity(String id, String name) { this.id = id; this.name = name; }

    static Identity check(Portal portal) throws Exception {
        String endpoint = portal.entry(Portal.INFO);
        HttpsURLConnection c = (HttpsURLConnection)new URL(endpoint).openConnection();
        c.setRequestMethod("GET");
        c.setUseCaches(false);
        c.setInstanceFollowRedirects(false);
        c.setConnectTimeout(8000);
        c.setReadTimeout(8000);
        c.setRequestProperty("Accept","application/json");
        try {
            int status = c.getResponseCode();
            requireIdentityResponse(endpoint, c.getURL().toExternalForm(), status,
                    c.getHeaderField("cf-mitigated"), c.getHeaderField("Content-Type"));
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) {
                byte[] block = new byte[1024];
                for (int n;(n=in.read(block))!=-1;) {
                    if (buf.size()+n>16384) throw new Invalid();
                    buf.write(block,0,n);
                }
            }
            JSONObject o = new JSONObject(new String(buf.toByteArray(), StandardCharsets.UTF_8));
            if (!"tradeloom-enterprise".equals(o.opt("product")) ||
                    !Integer.valueOf(1).equals(o.opt("protocol")) ||
                    !(o.opt("companyId") instanceof String) || !(o.opt("companyName") instanceof String)) throw new Invalid();
            String id = o.getString("companyId"), name = o.getString("companyName");
            if (!id.matches("[A-Za-z0-9_-]{1,128}") || !Portal.validName(name)) throw new Invalid();
            return new Identity(id,name);
        } finally { c.disconnect(); }
    }
    // Do not read an error or verification page as an identity document.
    static void requireIdentityResponse(String endpoint, String responseUrl, int status,
                                        String mitigation, String contentType) throws IOException {
        if (!endpoint.equals(responseUrl) || (status >= 300 && status < 400)) throw new Invalid();
        if (mitigation != null && "challenge".equalsIgnoreCase(mitigation.trim()))
            throw new Unavailable("公司地址被 Cloudflare 网页验证拦截，请联系公司管理员检查个人端连接地址。");
        if (status == 403)
            throw new Unavailable("核对企业时，服务器拒绝了访问（403）。请联系公司管理员核对连接地址和访问规则。");
        if (status == 401)
            throw new Unavailable("核对企业时，服务器要求先验证身份（401）。请联系公司管理员确认此地址的接入方式。");
        if (status == 530)
            throw new Unavailable("公司服务器的公网连接暂不可用。请联系公司管理员检查发布状态，稍后重试。");
        if (status == 502 || status == 503 || status == 504)
            throw new Unavailable("公司服务器暂时无法响应，请稍后重试。如果问题持续，请联系公司管理员检查服务状态。");
        if (status != 200 || contentType == null || !"application/json".equals(
                contentType.split(";",2)[0].toLowerCase(Locale.ROOT).trim())) throw new Invalid();
    }

    static class Unavailable extends IOException {
        private Unavailable(String message) { super(message); }
    }
    static class Invalid extends IOException {}
}
