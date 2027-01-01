package com.tradeloom.enterprise;

public final class PolicyTest {
    private static int checks;
    private static void check(boolean ok,String label) {
        if(!ok)throw new AssertionError(label);
        checks++;
    }
    private static final String INFO = "https://portal.example/api/connection-info/";
    private static String probe(int status, String mitigation, String url, String type) {
        try {
            Identity.requireIdentityResponse(INFO, url, status, mitigation, type);
            return "read-json";
        } catch (Identity.Unavailable outage) {
            return outage.getMessage();
        } catch (Identity.Invalid invalid) {
            return "invalid";
        } catch (java.io.IOException unexpected) {
            throw new AssertionError(unexpected);
        }
    }
    private static void identityResponses() {
        String denied = "核对企业时，服务器拒绝了访问（403）。请联系公司管理员核对连接地址和访问规则。";
        String auth = "核对企业时，服务器要求先验证身份（401）。请联系公司管理员确认此地址的接入方式。";
        String offline = "公司服务器的公网连接暂不可用。请联系公司管理员检查发布状态，稍后重试。";
        String gateway = "公司服务器暂时无法响应，请稍后重试。如果问题持续，请联系公司管理员检查服务状态。";
        String challenge = "公司地址被 Cloudflare 网页验证拦截，请联系公司管理员检查个人端连接地址。";
        for (String type : new String[]{null, "text/html", "application/json"}) {
            check(denied.equals(probe(403, null, INFO, type)), "direct 403");
            check(auth.equals(probe(401, null, INFO, type)), "direct 401");
            check(denied.equals(probe(403, "unrecognized", INFO, type)), "do not assume challenge");
            check(offline.equals(probe(530, null, INFO, type)), "public connection 530");
            for (int status : new int[]{502, 503, 504})
                check(gateway.equals(probe(status, null, INFO, type)), "gateway " + status);
        }
        for (int status : new int[]{200, 401, 403, 502, 503, 504, 530})
            check(challenge.equals(probe(status, " Challenge ", INFO, "application/json")), "challenge " + status);
        for (int status : new int[]{200, 301, 307, 401, 403, 503, 530})
            check("invalid".equals(probe(status, null, INFO+"other", "application/json")), "changed URL " + status);
        for (int status : new int[]{204, 301, 302, 303, 304, 307, 308, 400, 404, 500})
            check("invalid".equals(probe(status, null, INFO, "application/json")), "non-identity " + status);
        check("invalid".equals(probe(302, "challenge", INFO, "application/json")), "redirect first");
        for (String type : new String[]{null, "", "text/html", "text/plain", "application/jsonx"})
            check("invalid".equals(probe(200, null, INFO, type)), "wrong MIME");
        check("read-json".equals(probe(200, null, INFO, "Application/JSON; charset=UTF-8")), "JSON preflight");
    }
    public static void main(String[] args) {
        identityResponses();
        String[][] valid={
            {"Portal.Example/","https://portal.example"},
            {" HTTPS://PORTAL.EXAMPLE:443/ ","https://portal.example"},
            {"portal.example:8443","https://portal.example:8443"},
            {"127.0.0.1:443","https://127.0.0.1"},
            {"[::1]:8443","https://[::1]:8443"},
            {"xn--fiqs8s.example","https://xn--fiqs8s.example"},
            {"server","https://server"}};
        for(String[] pair:valid){
            Portal p=Portal.parse(pair[0]);
            check(p!=null && p.origin.equals(pair[1]),pair[0]);
        }
        String[] invalid={null,""," ","http://127.0.0.1","http://portal.example","ftp://portal.example",
            "//portal.example","file:///tmp","intent://portal.example","javascript:alert(1)","portal.example/enterprise/",
            "https://portal.example?next=1","https://portal.example#x","user@portal.example",
            "user:pass@portal.example","portal.example:","portal.example:0","portal.example:65536","portal.example:-1",
            "portal.example:0443","portal.example.","foo..bar","a b","a\nb","-broken.example","bad-.example",
            "255.256.1.2","127.1","127.001.0.1","0x7f.0.0.1","12345","a#b","%61.example","a\\b","企业.example",
            "a..com","[bad]","host:1:2","host/%2e","portal.example//"};
        for(String input:invalid)check(Portal.parse(input)==null,"unexpected origin "+input);
        Portal p=Portal.parse("portal.example");
        for(String s:new String[]{"/",Portal.INFO,Portal.HOME,Portal.MEMBERS,Portal.OWNER,Portal.LOGIN,
                "/enterprise/workbench/panes/trade-tasks/?order=123&tab=report#quick-report",
                "/accounts/login/?next=%2Fenterprise%2F",
                "/enterprise/?q=%E4%B8%AD", "/static/app.css"})
            check(p.allows(p.origin+s),s);
        for(String u:new String[]{"https://portal.example.evil.example/","https://sub.portal.example/",
                 "https://portal.example:8443/","http://portal.example/","https://portal.example@evil.example/",
                 "https://evil.example@portal.example/","data:text/html,test","intent://portal.example/",
                 "https://portal.example\\@other.example","https://portal.example./","https://portal.example\r.example",
                 "https://portal.example%00/","https://portal.example:4430/","https:////portal.example","file:///x",
                 "content://provider/example","https://portal.example:/","mailto:a@example.net",null})
            check(!p.allows(u),"unexpected allow "+u);
        check(p.allows("https://PORTAL.example:443/enterprise/"),"default port");
        check(!Portal.parse("portal.example:8443").allows(p.origin+"/"),"port mismatch");
        check(p.isEnterprise(p.entry(Portal.MEMBERS)),"report guard");
        check(!p.isEnterprise(p.entry(Portal.LOGIN)),"login isolation");
        check(p.entry(Portal.HOME).equals("https://portal.example/enterprise/"),"home");
        check(p.entry(Portal.MEMBERS).endsWith("/enterprise/workbench/panes/trade-tasks/"),"tasks");
        check(p.entry(Portal.OWNER).endsWith("/enterprise/workbench/panes/trade-operations/?workspace=erp"),"owner");
        check(p.entry(Portal.LOGIN).endsWith("/accounts/login/?next=%2Fenterprise%2F"),"login");
        check(p.entry(Portal.INFO).endsWith("/api/connection-info/"),"identity");
        boolean blocked=false;
        try {p.entry("/admin/");}catch(IllegalArgumentException e){blocked=true;}
        check(blocked,"entry whitelist");
        check(Portal.validName("织贸示例企业"),"name");
        check(!Portal.validName("a\u202Eb"),"directional control");
        check(!Portal.validName("x\ny"),"newline");
        check(!Portal.validName(""),"blank");
        check(!Portal.validName(new String(new char[81]).replace('\0','x')),"name length");
        check(Portal.GO.equals("io.github.ccch1mneyyy.dsh_app") && Portal.ORB.equals("top.dshorb.app"),"companions");
        System.out.println("PASS "+checks+" host JVM checks: identity responses, origins, page policy, routes, labels and companion IDs");
    }
}
