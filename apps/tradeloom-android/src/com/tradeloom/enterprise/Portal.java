package com.tradeloom.enterprise;

import java.net.URI;
import java.util.Locale;
import java.util.regex.Pattern;

/** The sole policy for parsing configuration, comparing origins, and choosing entry routes.
 * Only ASCII DNS/A-labels, canonical dotted decimal IPv4 and bracketed IPv6 are accepted.
 * No profile lookup, URI guessing or DNS call. Server-rendered links retain their query and fragment.
 */
final class Portal {
    static final String INFO = "/api/connection-info/";
    static final String HOME = "/enterprise/";
    static final String LOGIN = "/accounts/login/?next=%2Fenterprise%2F";
    static final String MEMBERS = "/enterprise/workbench/panes/trade-tasks/";
    static final String OWNER = "/enterprise/workbench/panes/trade-operations/?workspace=erp";
    static final String GO = "io.github.ccch1mneyyy.dsh_app";
    static final String ORB = "top.dshorb.app";
    private static final Pattern LABEL = Pattern.compile("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?");
    private static final Pattern IPV4 = Pattern.compile("(?:[0-9]{1,3}\\.){3}[0-9]{1,3}");
    private static final Pattern NUMBER = Pattern.compile("(?:[0-9]+|0x[0-9a-f]*)");
    final String origin;
    final String hostPort;
    private Portal(String hp) { hostPort = hp; origin = "https://" + hp; }

    static Portal parse(String input) {
        if (input == null || input.length() > 512) return null;
        String s = input.trim();
        if (s.isEmpty() || s.indexOf('\\') >= 0 || s.indexOf('%') >= 0 ||
                s.indexOf('@') >= 0 || !s.matches("[!-~]+")) return null;
        if (!s.regionMatches(true, 0, "https://", 0, 8)) s = "https://" + s;
        try {
            URI u = new URI(s);
            String a = u.getRawAuthority();
            String h = u.getHost();
            if (a == null || h == null || u.getRawUserInfo() != null || u.getRawQuery() != null ||
                    u.getRawFragment() != null || !(u.getRawPath().isEmpty() || u.getRawPath().equals("/"))) return null;
            h = h.toLowerCase(Locale.ROOT);
            int p = u.getPort();
            if (p == 0 || p > 65535 || !a.equalsIgnoreCase(h + (p == -1 ? "" : ":" + p))) return null;
            if (h.startsWith("[")) {
                if (!h.endsWith("]") || h.indexOf(':') == -1) return null;
            } else if (IPV4.matcher(h).matches()) {
                for (String field : h.split("\\.")) {
                    int n = Integer.parseInt(field);
                    if (n > 255 || !String.valueOf(n).equals(field)) return null;
                }
            } else {
                if (h.length() > 253 || NUMBER.matcher(h.substring(h.lastIndexOf('.') + 1)).matches()) return null;
                for (String part : h.split("\\.", -1)) if (!LABEL.matcher(part).matches()) return null;
            }
            return new Portal(h + (p < 0 || p == 443 ? "" : ":" + p));
        } catch (Exception malformed) { return null; }
    }

    boolean allows(String target) {
        if (target == null || !target.regionMatches(true,0,"https://",0,8)
                || target.indexOf('\\') >= 0) return false;
        for (int i=0; i<target.length(); i++) {
            char c = target.charAt(i);
            if (c <= 32 || c == 127) return false;
        }
        // Parse the literal authority including port. Do not apply suffix/prefix matching.
        int end = 8;
        while (end < target.length() && "/?#".indexOf(target.charAt(end)) < 0) end++;
        Portal p = parse(target.substring(0,end));
        return p != null && p.origin.equals(origin);
    }

    String entry(String route) {
        if (!HOME.equals(route) && !LOGIN.equals(route) && !MEMBERS.equals(route)
                && !OWNER.equals(route) && !INFO.equals(route)) throw new IllegalArgumentException("Unknown destination");
        return origin + route;
    }

    boolean isEnterprise(String url) {
        return allows(url) && url.startsWith(origin + HOME);
    }

    static boolean validName(String s) {
        if (s == null || s.trim().isEmpty() || s.codePointCount(0,s.length()) > 80) return false;
        for (int i=0;i<s.length();) {
            int ch = s.codePointAt(i);
            int cat = Character.getType(ch);
            if (cat == Character.CONTROL || cat == Character.FORMAT || cat == Character.SURROGATE
                    || cat == Character.LINE_SEPARATOR || cat == Character.PARAGRAPH_SEPARATOR) return false;
            i += Character.charCount(ch);
        }
        return true;
    }
}
